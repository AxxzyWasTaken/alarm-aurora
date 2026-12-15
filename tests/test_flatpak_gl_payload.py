import importlib.util
import json
import shutil
from pathlib import Path
import struct
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('gl_payload', ROOT / 'packages/aurora-flatpak-gl/validate-repository.py')
validator = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validator)
COMMIT = 'c208afc352e9d4c10ee71c883a369a9079dd7d84'


class PayloadValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.write('.aurora-mesa-commit', COMMIT)
        elf = b'\x7fELF\x02\x01' + bytes(12) + struct.pack('<H', 183)
        for name in ('libvulkan_asahi.so', 'libvulkan_lvp.so', 'libEGL_mesa.so.0',
                     'libGLX_mesa.so.0', 'libLLVM.so.22.1'):
            self.write('lib/' + name, elf + f' Mesa (git-{COMMIT[:10]}), Borealis'.encode())
        (self.root / 'lib/mesa').mkdir()
        for name in ('libgbm.so.1', 'libgallium-27.so'):
            self.write('lib/' + name, elf)
        for name in ('libEGL_mesa.so.0', 'libGLX_mesa.so.0', 'libgbm.so.1', 'libgallium-27.so'):
            (self.root / 'lib/mesa' / name).symlink_to('../' + name)
        for name in ('aurora', 'asahi', 'zink', 'swrast'):
            self.write('lib/dri/' + name + '_dri.so', elf)
        self.write('lib/dri/v4l2_request_drv_video.so', elf)
        for alias in ('aurora_drv_video.so', 'aurora-agx_drv_video.so', 'asahi_drv_video.so'):
            (self.root / 'lib/dri' / alias).symlink_to('v4l2_request_drv_video.so')
        for path, lib in (('vulkan/icd.d/asahi_icd.aarch64.json', 'libvulkan_asahi.so'),
                          ('vulkan/icd.d/lvp_icd.aarch64.json', 'libvulkan_lvp.so'),
                          ('glvnd/egl_vendor.d/50_mesa.json', 'libEGL_mesa.so.0')):
            self.write(path, json.dumps({'ICD': {'library_path': '/usr/lib/aarch64-linux-gnu/GL/aurora/lib/' + lib}}))
        self.write('share/drirc.d/00-hk-defaults.conf', 'hk_report_honeykrisp_driver_id')

    def write(self, path, value):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode() if isinstance(value, str) else value)

    def test_priority_cannot_override_unrelated_libraries(self):
        (self.root / 'lib/mesa/libLLVM.so.22.1').symlink_to('../libLLVM.so.22.1')
        with self.assertRaisesRegex(ValueError, 'priority'):
            validator.validate_payload(self.root, COMMIT)

    def test_missing_priority_link_rejects_stale_repository(self):
        (self.root / 'lib/mesa/libGLX_mesa.so.0').unlink()
        with self.assertRaisesRegex(ValueError, 'priority'):
            validator.validate_payload(self.root, COMMIT)

    def test_complete_payload(self):
        validator.validate_payload(self.root, COMMIT)

    def test_missing_gl_library_is_rejected_despite_valid_stamp(self):
        (self.root / 'lib/libEGL_mesa.so.0').unlink()
        with self.assertRaises(FileNotFoundError):
            validator.validate_payload(self.root, COMMIT)

    def test_wrong_architecture_is_rejected(self):
        self.write('lib/dri/asahi_dri.so', b'\x7fELF\x02\x01' + bytes(12) + struct.pack('<H', 62))
        with self.assertRaisesRegex(ValueError, 'not an AArch64'):
            validator.validate_payload(self.root, COMMIT)

    def test_unstamped_driver_info_is_rejected(self):
        path = self.root / 'lib/libvulkan_asahi.so'
        path.write_bytes(path.read_bytes()[:20] + b'Mesa 26.3.0-devel, Borealis')
        with self.assertRaisesRegex(ValueError, 'driverInfo'):
            validator.validate_payload(self.root, COMMIT)

    def test_symlink_outside_payload_is_rejected(self):
        path = self.root / 'lib/dri/asahi_dri.so'
        path.unlink()
        path.symlink_to('/bin/sh')
        with self.assertRaisesRegex(ValueError, 'escapes'):
            validator.validate_payload(self.root, COMMIT)

    def test_absent_json_target_is_rejected(self):
        self.write('glvnd/egl_vendor.d/50_mesa.json', json.dumps({'ICD': {'library_path': 'missing.so'}}))
        with self.assertRaisesRegex(ValueError, 'library_path'):
            validator.validate_payload(self.root, COMMIT)

    def test_existing_but_wrong_json_target_is_rejected(self):
        self.write('vulkan/icd.d/asahi_icd.aarch64.json',
                   json.dumps({'ICD': {'library_path': 'libvulkan_lvp.so'}}))
        with self.assertRaisesRegex(ValueError, 'wrong driver'):
            validator.validate_payload(self.root, COMMIT)

    def rename_to_new_names(self):
        # The names Mesa installs after renaming asahi -> aurora and hk -> borealis.
        (self.root / 'lib/libvulkan_asahi.so').rename(self.root / 'lib/libvulkan_aurora.so')
        self.write('vulkan/icd.d/asahi_icd.aarch64.json',
                   json.dumps({'comment': 'Masked by org.freedesktop.Platform.GL.aurora'}) + '\n')
        self.write('vulkan/icd.d/aurora_icd.aarch64.json', json.dumps(
            {'ICD': {'library_path': '/usr/lib/aarch64-linux-gnu/GL/aurora/lib/libvulkan_aurora.so'}}))
        (self.root / 'share/drirc.d/00-hk-defaults.conf').rename(
            self.root / 'share/drirc.d/00-borealis-defaults.conf')

    def test_new_names_only_payload(self):
        self.rename_to_new_names()
        validator.validate_payload(self.root, COMMIT)

    def test_new_names_without_shadow_mask_is_rejected(self):
        self.rename_to_new_names()
        (self.root / 'vulkan/icd.d/asahi_icd.aarch64.json').unlink()
        with self.assertRaisesRegex(ValueError, 'shadow mask'):
            validator.validate_payload(self.root, COMMIT)

    def test_new_names_unstamped_driver_info_is_rejected(self):
        self.rename_to_new_names()
        path = self.root / 'lib/libvulkan_aurora.so'
        path.write_bytes(path.read_bytes()[:20] + b'Mesa 26.3.0-devel, Borealis')
        with self.assertRaisesRegex(ValueError, 'driverInfo'):
            validator.validate_payload(self.root, COMMIT)

    def test_new_icd_selecting_the_old_driver_is_rejected(self):
        self.rename_to_new_names()
        self.write('lib/libvulkan_asahi.so', b'stale')
        self.write('vulkan/icd.d/aurora_icd.aarch64.json', json.dumps(
            {'ICD': {'library_path': 'libvulkan_asahi.so'}}))
        with self.assertRaisesRegex(ValueError, 'wrong driver'):
            validator.validate_payload(self.root, COMMIT)

    def test_missing_drirc_defaults_is_rejected(self):
        (self.root / 'share/drirc.d/00-hk-defaults.conf').unlink()
        with self.assertRaisesRegex(ValueError, 'none of'):
            validator.validate_payload(self.root, COMMIT)


class RepositoryValidationTests(PayloadValidationTests):
    def setUp(self):
        super().setUp()
        self.repo = self.root.parent / (self.root.name + '-repo')
        self.repo.mkdir()
        self.addCleanup(shutil.rmtree, self.repo)
        for branch in validator.BRANCHES:
            tree = self.repo / branch
            shutil.copytree(self.root, tree / 'files', symlinks=True)
            (tree / 'metadata').write_text(
                f'[Runtime]\nname={validator.ID}\n'
                f'[ExtensionOf]\nref=runtime/org.freedesktop.Platform/aarch64/{branch}\npriority=10\n')
            (self.repo / f'aurora-mesa-commit.{branch}').write_text(COMMIT)

    def validate_repo(self):
        def checkout(ref, tree):
            shutil.copytree(self.repo / ref.rsplit('/', 1)[1], tree, symlinks=True)
        validator.validate(self.repo, COMMIT, checkout)

    def test_both_complete_branches(self):
        self.validate_repo()

    def test_missing_library_in_second_branch(self):
        (self.repo / '26.08/files/lib/libEGL_mesa.so.0').unlink()
        with self.assertRaises(FileNotFoundError):
            self.validate_repo()

    def test_stale_payload_with_correct_outer_stamp(self):
        (self.repo / '26.08/files/.aurora-mesa-commit').write_text('b' * 40)
        with self.assertRaisesRegex(ValueError, 'wrong Mesa commit'):
            self.validate_repo()

    def test_wrong_runtime_and_priority(self):
        path = self.repo / '25.08/metadata'
        text = path.read_text()
        for bad in (text.replace('priority=10', 'priority=0'), text.replace('/25.08', '/24.08')):
            path.write_text(bad)
            with self.assertRaisesRegex(ValueError, 'identity or priority'):
                self.validate_repo()

    def test_stamp_only_export(self):
        shutil.rmtree(self.repo / '25.08/files')
        with self.assertRaises(FileNotFoundError):
            self.validate_repo()

    def test_mismatched_branch_icd_names_are_rejected(self):
        b26 = self.repo / '26.08/files'
        (b26 / 'lib/libvulkan_asahi.so').rename(b26 / 'lib/libvulkan_aurora.so')
        (b26 / 'vulkan/icd.d/asahi_icd.aarch64.json').write_text(
            json.dumps({'comment': 'Masked by org.freedesktop.Platform.GL.aurora'}) + '\n')
        (b26 / 'vulkan/icd.d/aurora_icd.aarch64.json').write_text(json.dumps(
            {'ICD': {'library_path': '/usr/lib/aarch64-linux-gnu/GL/aurora/lib/libvulkan_aurora.so'}}))
        (b26 / 'share/drirc.d/00-hk-defaults.conf').rename(b26 / 'share/drirc.d/00-borealis-defaults.conf')
        with self.assertRaisesRegex(ValueError, 'disagree on the Vulkan ICD name'):
            self.validate_repo()

    def test_missing_vaapi_driver_is_rejected(self):
        (self.root / 'lib/dri/aurora_drv_video.so').unlink()
        with self.assertRaises(FileNotFoundError):
            validator.validate_payload(self.root, COMMIT)

    def test_missing_aurora_agx_vaapi_alias_is_rejected(self):
        (self.root / 'lib/dri/aurora-agx_drv_video.so').unlink()
        with self.assertRaises(FileNotFoundError):
            validator.validate_payload(self.root, COMMIT)
