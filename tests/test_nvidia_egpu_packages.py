import hashlib
import json
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class NvidiaEgpuPackageTests(unittest.TestCase):
    def test_sources_pins_match_pkgbuilds(self):
        pins = json.loads((ROOT / 'sources.json').read_text())
        for name in ('nvidia-open-aurora-dkms', 'aurora-nvidia-egpu', 'aurora-nvidia-egpu-upload-shadow'):
            pkgbuild = (ROOT / 'packages' / name / 'PKGBUILD').read_text()
            with self.subTest(package=name):
                self.assertIn(pins[name]['commit'], pkgbuild)
                self.assertIn(pins[name]['sha256'], pkgbuild)
                self.assertRegex(pkgbuild, rf"(?m)^pkgver={re.escape(pins[name]['version'])}$")

    def test_local_dkms_sources_checksums_are_current(self):
        directory = ROOT / 'packages/nvidia-open-aurora-dkms'
        result = subprocess.check_output(
            ['bash', '-c',
             'source "$1"; for i in "${!source[@]}"; do printf "%s %s\\n" "${source[$i]}" "${sha256sums[$i]}"; done',
             'sources', str(directory / 'PKGBUILD')],
            text=True,
        )
        for line in result.splitlines():
            src, digest = line.split()
            if '://' not in src:
                with self.subTest(source=src):
                    self.assertEqual(hashlib.sha256((directory / src).read_bytes()).hexdigest(), digest)

    def test_egpu_packages_are_opt_in(self):
        boot = (ROOT / 'packages/aurora-boot/PKGBUILD').read_text()
        self.assertNotIn('aurora-nvidia-egpu', boot)
        self.assertNotIn('nvidia-open-aurora-dkms', boot)
        self.assertNotIn('aurora-nvidia-egpu-upload-shadow', boot)

    def test_egpu_runtime_declares_nvidia_userspace(self):
        pkgbuild = (ROOT / 'packages/aurora-nvidia-egpu/PKGBUILD').read_text()
        self.assertIn("'nvidia-utils'", pkgbuild)
        dkms_pb = (ROOT / 'packages/nvidia-open-aurora-dkms/PKGBUILD').read_text()
        self.assertIn('"nvidia-utils=${pkgver}"', dkms_pb)

    def test_dkms_conf_and_apple_silicon_patch_contents(self):
        dkms = (ROOT / 'packages/nvidia-open-aurora-dkms/dkms.conf').read_text()
        self.assertIn('PACKAGE_NAME="nvidia-open-aurora"', dkms)
        self.assertIn('TARGET_ARCH=aarch64', dkms)
        patch = (ROOT / 'packages/nvidia-open-aurora-dkms/0001-apple-silicon-16k-subpage-ioremap-np.patch').read_text()
        self.assertIn('ioremap_np', patch)
        self.assertIn('remap_pfn_range_offset', patch)
        self.assertIn('RM_PAGE_SIZE', patch)
        patch2 = (ROOT / 'packages/nvidia-open-aurora-dkms/0002-nvidia-drm-avoid-mode-config-mutex-deadlock-on-master-drop.patch').read_text()
        self.assertIn('DRM_MODESET_LOCK_ALL_BEGIN', patch2)
        self.assertIn('DRM_MODESET_LOCK_ALL_END', patch2)
        self.assertIn('cp_event_pending', patch2)


if __name__ == '__main__':
    unittest.main()
