import concurrent.futures
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import unittest
import sys
import tarfile
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('prepare_proton', ROOT / 'packages/aurora-proton/prepare-proton.py')
bootstrap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bootstrap)


class ProtonPreparation(unittest.TestCase):
    def setUp(self):
        self.temporary = self.enterContext(tempfile.TemporaryDirectory(prefix='aurora proton '))
        self.root = Path(self.temporary)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.packaged = self.root / 'packaged'
        self.packaged.mkdir()
        self.current = self.packaged / 'current'
        self.archive = self.root / 'GE-fixture.tar.gz'
        with tarfile.open(self.archive, 'w:gz') as archive:
            for name, value, mode in [('proton', b'#!/bin/sh\nexit 0\n', 0o755),
                                      ('compatibilitytool.vdf', b'GE-Proton11-9-aarch64', 0o644),
                                      ('LICENSE', b'GE license text\n', 0o644),
                                      ('LICENSE.OFL', b'OFL license text\n', 0o644),
                                      ('files/lib/wine/dxvk/aarch64-windows/d3d11.dll', b'original arm', 0o644),
                                      ('files/lib/wine/dxvk/i386-windows/d3d11.dll', b'original x86', 0o644),
                                      ('files/lib/wine/aarch64-windows/ntdll.dll', b'original pe', 0o644),
                                      ('files/lib/wine/aarch64-unix/ntdll.so', b'original fixture', 0o644),
                                      ('files/lib/wine/aarch64-unix/win32u.so', b'original win32u', 0o644),
                                      ('files/lib/wine/aarch64-unix/libarm64ecfex.so', b'orig ec unix', 0o644),
                                      ('files/lib/wine/aarch64-unix/libwow64fex.so', b'orig wow unix', 0o644),
                                      ('files/lib/wine/aarch64-windows/libarm64ecfex.dll', b'orig ec dll', 0o644),
                                      ('files/lib/wine/aarch64-windows/libwow64fex.dll', b'orig wow dll', 0o644)]:
                member = tarfile.TarInfo('GE-Proton11-9-aarch64/' + name)
                member.size, member.mode = len(value), mode
                archive.addfile(member, io.BytesIO(value))
        self.source = self.revision('Aurora-Proton11-9-1.alarm')
        self.current.symlink_to(self.source)
        self.lib = self.root / 'lib'
        self.lib.mkdir()
        self.prepare = self.lib / 'prepare-proton'
        self.prepare.write_text((ROOT / 'packages/aurora-steam-native/prepare-proton').read_text()
                                .replace('@PROTON@', shlex.quote(str(self.current)))
                                .replace('#!/bin/bash\n', '#!' + shutil.which('bash') + '\n', 1))
        self.prepare.chmod(0o755)
        self.env = {**os.environ, 'HOME': str(self.home), 'XDG_DATA_HOME': str(self.home / 'data'),
                    'XDG_CACHE_HOME': str(self.home / 'cache'), 'AURORA_PROTON_ARCHIVE': str(self.archive)}
        self.env.pop('STEAM_EXTRA_COMPAT_TOOLS_PATHS', None)
        self.env.pop('AURORA_STEAM_PROTON', None)

    def revision(self, name, with_fex=True):
        path = self.packaged / name
        path.mkdir()
        shutil.copyfile(ROOT / 'packages/aurora-proton/prepare-proton.py', path / 'prepare-proton.py')
        (path / 'ntdll.so').write_bytes(b'patched fixture')
        ntdll_sha = bootstrap.digest(path / 'ntdll.so')
        manifest = {'schema': 1, 'archive_sha256': bootstrap.digest(self.archive),
                    'archive_bytes': self.archive.stat().st_size, 'archive_name': self.archive.name,
                    'archive_root': 'GE-Proton11-9-aarch64', 'archive_url': 'https://example.invalid/pinned.tar.gz',
                    'ntdll_sha256': ntdll_sha,
                    'original_tool': 'GE-Proton11-9-aarch64', 'tool': 'Aurora-Proton11-9'}
        if with_fex:
            (path / 'fex/aarch64-unix').mkdir(parents=True)
            (path / 'fex/aarch64-windows').mkdir(parents=True)
            fex_files = {
                'files/lib/wine/aarch64-windows/ntdll.dll': ('ntdll.dll', b'patched pe'),
                'files/lib/wine/aarch64-unix/win32u.so': ('win32u.so', b'patched win32u'),
                'files/lib/wine/aarch64-unix/libarm64ecfex.so': ('fex/aarch64-unix/libarm64ecfex.so', b'patched ec unix'),
                'files/lib/wine/aarch64-unix/libwow64fex.so': ('fex/aarch64-unix/libwow64fex.so', b'patched wow unix'),
                'files/lib/wine/aarch64-windows/libarm64ecfex.dll': ('fex/aarch64-windows/libarm64ecfex.dll', b'patched ec dll'),
                'files/lib/wine/aarch64-windows/libwow64fex.dll': ('fex/aarch64-windows/libwow64fex.dll', b'patched wow dll'),
            }
            replacements = {'files/lib/wine/aarch64-unix/ntdll.so': {'source': 'ntdll.so', 'sha256': ntdll_sha}}
            for target_rel, (src_rel, content) in fex_files.items():
                (path / src_rel).write_bytes(content)
                replacements[target_rel] = {'source': src_rel, 'sha256': bootstrap.digest(path / src_rel)}
            manifest['replacements'] = replacements
        (path / 'manifest.json').write_text(json.dumps(manifest))
        return path

    def run_prepare(self):
        return subprocess.run([str(self.prepare)], env=self.env, capture_output=True, text=True)

    def run_environment(self, **changes):
        env = {**self.env, **changes}
        script = 'lib=$1; source "$2"; printf "%s" "${STEAM_EXTRA_COMPAT_TOOLS_PATHS-absent}"'
        return subprocess.run(['bash', '-euc', script, 'fixture', str(self.lib),
                               str(ROOT / 'packages/aurora-steam-native/proton-env')],
                              env=env, capture_output=True, text=True)

    def test_copy_is_writable_and_preserves_personal_settings_on_repeat(self):
        result = self.run_prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        target = Path(result.stdout.strip())
        self.assertEqual(target.name, self.source.name)
        self.assertTrue((target / 'proton').stat().st_mode & 0o200)
        self.assertEqual((target / '.aurora-proton-source').read_text().strip(), str(self.source))
        settings = target / 'user_settings.py'
        settings.write_text('user_settings = {"PROTON_LOG": "1"}\n')
        self.assertEqual(self.run_prepare().returncode, 0)
        self.assertEqual(settings.read_text(), 'user_settings = {"PROTON_LOG": "1"}\n')
        self.assertFalse((self.source / 'user_settings.py').exists())
        self.assertEqual((target / 'files/lib/wine/aarch64-unix/ntdll.so').read_bytes(), b'patched fixture')
        self.assertEqual((target / 'files/lib/wine/aarch64-windows/ntdll.dll').read_bytes(), b'patched pe')
        self.assertEqual((target / 'files/lib/wine/aarch64-unix/win32u.so').read_bytes(), b'patched win32u')
        self.assertEqual((target / 'files/lib/wine/aarch64-unix/libarm64ecfex.so').read_bytes(), b'patched ec unix')
        self.assertEqual((target / 'files/lib/wine/aarch64-unix/libwow64fex.so').read_bytes(), b'patched wow unix')
        self.assertEqual((target / 'files/lib/wine/aarch64-windows/libarm64ecfex.dll').read_bytes(), b'patched ec dll')
        self.assertEqual((target / 'files/lib/wine/aarch64-windows/libwow64fex.dll').read_bytes(), b'patched wow dll')
        self.assertEqual((target / 'LICENSE').read_bytes(), b'GE license text\n')
        self.assertEqual((target / 'LICENSE.OFL').read_bytes(), b'OFL license text\n')
        self.assertEqual((target / 'compatibilitytool.vdf').read_text(), 'Aurora-Proton11-9')

    def test_dxvk_replacement_only_changes_the_selected_architecture(self):
        rel = 'dxvk/aarch64-windows/d3d11.dll'
        dll = self.source / rel
        dll.parent.mkdir(parents=True)
        dll.write_bytes(b'patched arm')
        path = self.source / 'manifest.json'
        manifest = json.loads(path.read_text())
        manifest['replacements']['files/lib/wine/' + rel] = {'source': rel, 'sha256': bootstrap.digest(dll)}
        path.write_text(json.dumps(manifest))
        result = self.run_prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        wine = Path(result.stdout.strip()) / 'files/lib/wine'
        self.assertEqual((wine / rel).read_bytes(), b'patched arm')
        self.assertEqual((wine / 'dxvk/i386-windows/d3d11.dll').read_bytes(), b'original x86')

    def test_tampered_ntdll_dll_prevents_publishing_either_half(self):
        (self.source / 'ntdll.dll').write_bytes(b'tampered')
        with mock.patch.object(bootstrap, 'extract') as extract:
            with self.assertRaisesRegex(ValueError, 'ntdll.dll'):
                bootstrap.prepare(self.source, self.home / 'data', self.home / 'cache', self.archive)
            extract.assert_not_called()
        self.assertFalse((self.home / 'data/aurora-proton' / self.source.name).exists())

    def test_tampered_packaged_fex_dll_is_rejected_before_extraction(self):
        (self.source / 'fex/aarch64-windows/libarm64ecfex.dll').write_bytes(b'tampered dll')
        with mock.patch.object(bootstrap, 'extract') as extract:
            with self.assertRaisesRegex(ValueError, 'libarm64ecfex.dll'):
                bootstrap.prepare(self.source, self.home / 'data', self.home / 'cache', self.archive)
            extract.assert_not_called()
        self.assertFalse((self.home / 'data/aurora-proton' / self.source.name).exists())

    def test_legacy_ntdll_only_manifest_still_prepares_for_rollback(self):
        legacy = self.revision('Aurora-Proton11-9-0.alarm', with_fex=False)
        self.current.unlink()
        self.current.symlink_to(legacy)
        result = self.run_prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        target = Path(result.stdout.strip())
        self.assertEqual((target / 'files/lib/wine/aarch64-unix/ntdll.so').read_bytes(), b'patched fixture')
        self.assertEqual((target / 'files/lib/wine/aarch64-windows/ntdll.dll').read_bytes(), b'original pe')
        self.assertEqual((target / 'files/lib/wine/aarch64-windows/libarm64ecfex.dll').read_bytes(), b'orig ec dll')

    def test_distro_revision_change_keeps_old_copy_and_uses_new_payload(self):
        old = Path(self.run_prepare().stdout.strip())
        (old / 'user_settings.py').write_text('personal settings')
        newer = self.revision('Aurora-Proton11-9-2.alarm')
        self.current.unlink()
        self.current.symlink_to(newer)
        result = self.run_prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        new = Path(result.stdout.strip())
        self.assertNotEqual(old, new)
        self.assertEqual(new.name, newer.name)
        self.assertEqual((old / 'user_settings.py').read_text(), 'personal settings')
        self.assertFalse((new / 'user_settings.py').exists())

    def test_unmanaged_existing_target_is_not_overwritten(self):
        target = self.home / 'data/aurora-proton' / self.source.name
        target.mkdir(parents=True)
        (target / 'personal').write_text('preserve')
        result = self.run_prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(target.iterdir()), [target / 'personal'])
        self.assertEqual((target / 'personal').read_text(), 'preserve')

    def test_nonempty_custom_paths_and_optout_do_not_prepare_default(self):
        custom = '/home/owner/my tool:/home/owner/another tool'
        result = self.run_environment(STEAM_EXTRA_COMPAT_TOOLS_PATHS=custom)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, custom)
        result = self.run_environment(AURORA_STEAM_PROTON='0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'absent')
        self.assertFalse((self.home / 'data').exists())

    def test_preparation_failure_does_not_stop_the_launcher(self):
        target = self.home / 'data/aurora-proton' / self.source.name
        target.mkdir(parents=True)
        (target / 'personal').write_text('preserve')
        result = self.run_environment()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'absent')
        self.assertIn('Continuing without Aurora Proton.', result.stderr)
        self.assertEqual((target / 'personal').read_text(), 'preserve')

    def test_absent_optional_package_starts_quietly_without_tool(self):
        self.current.unlink()
        result = self.run_environment()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'absent')
        self.assertEqual(result.stderr, '')
        self.assertFalse((self.home / 'data').exists())

    def test_steam_lists_aurora_proton_as_optional(self):
        rows = subprocess.check_output(['bash', '-c', 'source "$1"; package_aurora-steam-native() { :; }; '
                                        'sed -n "/^package_aurora-steam-native/,/^}/p" "$1"', 'fixture',
                                        str(ROOT / 'packages/aurora-steam-native/PKGBUILD')], text=True)
        depends = rows[rows.index('depends=('):rows.index('optdepends=(')]
        self.assertNotIn('aurora-proton', depends)
        self.assertIn("'aurora-proton: ", rows[rows.index('optdepends=('):])

    def test_empty_custom_paths_prepare_the_default(self):
        result = self.run_environment(STEAM_EXTRA_COMPAT_TOOLS_PATHS='')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout).name, self.source.name)
        self.assertTrue(Path(result.stdout).is_dir())

    def test_empty_xdg_directory_variables_use_home_defaults(self):
        self.env.update(XDG_DATA_HOME='', XDG_CACHE_HOME='')
        result = self.run_prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(result.stdout.strip()), self.home / '.local/share/aurora-proton' / self.source.name)

    def test_tampered_offline_archive_is_rejected_before_extraction(self):
        self.archive.write_bytes(self.archive.read_bytes() + b'tampered')
        with mock.patch.object(bootstrap, 'extract') as extract:
            with self.assertRaisesRegex(ValueError, 'pinned SHA256'):
                bootstrap.prepare(self.source, self.home / 'data', self.home / 'cache', self.archive)
            extract.assert_not_called()
        self.assertFalse((self.home / 'data/aurora-proton' / self.source.name).exists())

    def test_bad_arm64x_inventory_cannot_publish_a_tool(self):
        shutil.copyfile(ROOT / 'packages/aurora-proton/arm64x.py', self.source / 'arm64x.py')
        path = self.source / 'manifest.json'
        manifest = json.loads(path.read_text())
        manifest.update(schema=2, arm64x={})
        path.write_text(json.dumps(manifest))
        result = self.run_prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ARM64X inventory', result.stderr)
        parent = self.home / 'data/aurora-proton'
        self.assertFalse((parent / self.source.name).exists())
        self.assertEqual(list(parent.glob('.install.*')), [])

    def test_interrupted_extraction_does_not_publish_and_can_retry(self):
        def interrupted(archive, directory, root):
            (directory / 'partial').write_bytes(b'partial')
            raise OSError('interrupted extraction')
        with mock.patch.object(bootstrap, 'extract', side_effect=interrupted):
            with self.assertRaisesRegex(OSError, 'interrupted extraction'):
                bootstrap.prepare(self.source, self.home / 'data', self.home / 'cache', self.archive)
        parent = self.home / 'data/aurora-proton'
        self.assertFalse((parent / self.source.name).exists())
        self.assertEqual(list(parent.glob('.install.*')), [])
        self.assertEqual(self.run_prepare().returncode, 0)

    def test_unsafe_archive_links_cannot_write_outside_staging(self):
        malicious = self.root / 'unsafe.tar.gz'
        with tarfile.open(malicious, 'w:gz') as archive:
            link = tarfile.TarInfo('GE-Proton11-9-aarch64/escape')
            link.type, link.linkname = tarfile.SYMTYPE, str(self.home)
            archive.addfile(link)
            member = tarfile.TarInfo('GE-Proton11-9-aarch64/escape/should-not-exist')
            member.size = 3
            archive.addfile(member, io.BytesIO(b'bad'))
        with self.assertRaises(tarfile.FilterError):
            bootstrap.extract(malicious, self.root / 'staging', 'GE-Proton11-9-aarch64')
        self.assertFalse((self.home / 'should-not-exist').exists())

    def test_desktop_notification_failure_keeps_terminal_progress(self):
        stderr = io.StringIO()
        with (mock.patch.dict(os.environ, {'WAYLAND_DISPLAY': 'wayland-fixture'}, clear=True),
              mock.patch.object(bootstrap.sys, 'stderr', stderr),
              mock.patch.object(bootstrap.subprocess, 'run', side_effect=FileNotFoundError) as notify):
            bootstrap.report_progress('Preparing Aurora Proton')
        self.assertIn('Preparing Aurora Proton', stderr.getvalue())
        self.assertEqual(notify.call_args.args[0],
                         ['notify-send', 'Aurora Proton', 'Preparing Aurora Proton'])

    def test_failed_tampered_truncated_and_oversized_downloads_do_not_publish_cache(self):
        manifest = json.loads((self.source / 'manifest.json').read_text())
        content = self.archive.read_bytes()
        bad_bodies = [content[:-1], content + b'extra', b'x' * len(content)]
        for index, body in enumerate(bad_bodies):
            cache = self.root / f'cache-{index}'
            with mock.patch.object(bootstrap.urllib.request, 'urlopen', return_value=io.BytesIO(body)):
                with self.assertRaises(ValueError):
                    bootstrap.verified_archive(manifest, cache)
            self.assertEqual(list(cache.iterdir()), [])
        cache = self.root / 'failed-download'
        with mock.patch.object(bootstrap.urllib.request, 'urlopen', side_effect=OSError('network failed')):
            with self.assertRaisesRegex(OSError, 'network failed'):
                bootstrap.verified_archive(manifest, cache)
        self.assertEqual(list(cache.iterdir()), [])
        with mock.patch.object(bootstrap.urllib.request, 'urlopen', return_value=io.BytesIO(content)):
            archive = bootstrap.verified_archive(manifest, cache)
        self.assertEqual(bootstrap.digest(archive), manifest['archive_sha256'])

    def test_corrupt_cached_archive_is_replaced_only_by_verified_download(self):
        manifest = json.loads((self.source / 'manifest.json').read_text())
        cache = self.root / 'corrupt-cache'
        cache.mkdir()
        archive = cache / (manifest['archive_sha256'] + '.tar.gz')
        archive.write_bytes(b'corrupt cache')
        with mock.patch.object(bootstrap.urllib.request, 'urlopen', return_value=io.BytesIO(b'bad')):
            with self.assertRaises(ValueError):
                bootstrap.verified_archive(manifest, cache)
        self.assertEqual(archive.read_bytes(), b'corrupt cache')
        self.assertEqual(list(cache.iterdir()), [archive])
        with mock.patch.object(bootstrap.urllib.request, 'urlopen',
                               return_value=io.BytesIO(self.archive.read_bytes())):
            self.assertEqual(bootstrap.verified_archive(manifest, cache), archive)
        self.assertEqual(bootstrap.digest(archive), manifest['archive_sha256'])

    def test_simultaneous_steam_and_play_preparation_is_safe(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: self.run_prepare(), range(2)))
        for result in results:
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(results[0].stdout, results[1].stdout)
        self.assertEqual(list((self.home / 'data/aurora-proton').glob('.install.*')), [])

    def public_launcher(self, name):
        (self.lib / 'bin').mkdir(exist_ok=True)
        reporter = ('#!' + sys.executable + '\nimport json,os,sys,shutil\n'
                    'print(json.dumps({"compat":os.environ.get("STEAM_EXTRA_COMPAT_TOOLS_PATHS"),'
                    '"system":os.environ.get("AURORA_SYSTEM_LAUNCHERS"),'
                    '"launcher":os.environ.get("AURORA_STEAM_LAUNCHER"),'
                    '"runtime_launcher":shutil.which("steam-runtime-launcher-service"),"argv":sys.argv[1:]}))\n')
        for entry in ('steam-native4k', 'aurora-play'):
            executable = self.lib / 'bin' / entry
            executable.write_text(reporter)
            executable.chmod(0o755)
        shutil.copyfile(ROOT / 'packages/aurora-steam-native/proton-env', self.lib / 'proton-env')
        pages = self.root / 'userpages'
        pages.write_text('#!' + shutil.which('bash') + '\n[ "$1" = 4k ] || exit 64\nshift\nexec "$@"\n')
        pages.chmod(0o755)
        launcher = self.root / name
        launcher.write_text((ROOT / 'packages/aurora-steam-native' / name).read_text()
                            .replace('@LIBDIR@', shlex.quote(str(self.lib)))
                            .replace('@USERPAGES@', '/unavailable-userpages')
                            .replace('@USER4K_HINT@', 'fixture hint'))
        return launcher, {**self.env, 'AURORA_STEAM_ROOT': str(self.root / 'native prefix'),
                          'AURORA_USERPAGES_LAUNCHER': str(pages)}

    def test_public_steam_prepares_tool_and_keeps_installer_on_system_launchers(self):
        launcher, env = self.public_launcher('steam')
        result = subprocess.run(['bash', str(launcher), 'argument with spaces'], env=env,
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        row = json.loads(result.stdout)
        self.assertEqual(Path(row['compat']).name, self.source.name)
        self.assertEqual(row['system'], '1')
        self.assertEqual(row['argv'], ['argument with spaces'])

    def test_public_steam_exposes_runtime_launcher_for_default_and_custom_roots(self):
        launcher, env = self.public_launcher('steam')
        for custom in (False, True):
            with self.subTest(custom_root=custom):
                current_env = env.copy()
                if custom:
                    steam_root = Path(current_env['AURORA_STEAM_ROOT'])
                else:
                    current_env.pop('AURORA_STEAM_ROOT')
                    steam_root = self.home / '.steam/root'
                    client = steam_root / 'steamrtarm64/steam'
                    client.parent.mkdir(parents=True)
                    client.write_text('#!/bin/sh\nexit 0\n')
                    client.chmod(0o755)
                runtime = steam_root / 'steamapps/common/SteamLinuxRuntime_4-arm64/pressure-vessel/bin/steam-runtime-launcher-service'
                runtime.parent.mkdir(parents=True)
                runtime.write_text('#!/bin/sh\nexit 0\n')
                runtime.chmod(0o755)
                result = subprocess.run(['bash', str(launcher)], env=current_env, text=True, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)['runtime_launcher'], str(runtime))

    def test_public_play_prepares_tool_and_selects_public_steam_but_help_is_inert(self):
        launcher, env = self.public_launcher('aurora-play')
        result = subprocess.run(['bash', str(launcher), '--help'], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(json.loads(result.stdout)['compat'])
        self.assertFalse((self.home / 'data').exists())
        result = subprocess.run(['bash', str(launcher)], env=env, text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        row = json.loads(result.stdout)
        self.assertEqual(Path(row['compat']).name, self.source.name)
        self.assertEqual(row['launcher'], '/usr/bin/steam')


class ProtonDXVK(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('verify_proton', ROOT / 'packages/aurora-proton/verify-proton.py')
        self.verify = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.verify)
        self.wine = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.wine / 'kernel32.dll').touch()

    def check(self, **changes):
        def readobj(tool, mode, path):
            defaults = {
                '--file-headers': 'Machine: IMAGE_FILE_MACHINE_ARM64 (0xAA64)',
                '--coff-exports': 'Ordinal: 1\n  Name: Function\n  RVA: 0x1200\n'
                                  'Ordinal: 2\n  Name: \n  RVA: 0x0\n'
                                  'Ordinal: 3\n  Name: \n  RVA: 0x1204\n',
                '--coff-imports': 'Import {\n  Name: kernel32.dll\n  Symbol: Function (1)\n}',
            }
            if path == 'built/d3d9.dll':
                defaults.update(changes)
            return defaults[mode]

        with mock.patch.object(self.verify, 'output', side_effect=readobj), mock.patch('builtins.print'):
            self.verify.verify_graphics('ge', 'built', self.wine, self.verify.DXVK_DLLS)

    def test_accepts_matching_interfaces_and_ignores_empty_export_slots(self):
        self.check(**{'--coff-exports': 'Ordinal: 1\n  Name: Function\n  RVA: 0x2100\n'
                                       'Ordinal: 3\n  Name: \n  RVA: 0x2104\n'})

    def test_rejects_missing_ordinal_only_export(self):
        with self.assertRaisesRegex(ValueError, 'd3d9.dll PE exports differ'):
            self.check(**{'--coff-exports': 'Ordinal: 1\n  Name: Function\n  RVA: 0x2100\n'})

    def test_rejects_different_machine(self):
        with self.assertRaisesRegex(ValueError, 'machine differs'):
            self.check(**{'--file-headers': 'Machine: IMAGE_FILE_MACHINE_AMD64'})

    def test_rejects_unresolved_import(self):
        with self.assertRaisesRegex(ValueError, 'unresolved imports'):
            self.check(**{'--coff-imports': 'Import {\n  Name: kernel32.dll\n  Symbol: Missing (2)\n}'})


class ProtonSources(unittest.TestCase):
    def test_ge_11_9_keeps_fast_wake_and_applies_yield_backoff_last(self):
        recipe = ROOT / 'packages/aurora-proton/PKGBUILD'
        patches = subprocess.check_output(['bash', '-c', 'source "$1"; echo "${_ntdll_patches[*]}"',
                                           'fixture', str(recipe)], text=True).split()
        self.assertIn('ge-proton11-9/wine-arm64-futex-queue-fast-wake.patch', patches)
        self.assertEqual(patches[patches.index('wine-arm64-slim-syscall-dispatcher.patch') + 1],
                         'wine-arm64-fast-emulation-return.patch')
        self.assertIn('wine-win32u-message-poll-yield.patch', patches)
        self.assertIn('wine-share-unaligned-image-sections.patch', patches)
        self.assertEqual(patches[-1], 'wine-arm64-yield-spin-backoff.patch')

    def test_dxvk_recipe_verifies_the_exact_set_it_installs(self):
        recipe = ROOT / 'packages/aurora-proton/PKGBUILD'
        dlls = subprocess.check_output(['bash', '-c', 'source "$1"; echo "${_dxvk_dlls[*]}"',
                                        'fixture', str(recipe)], text=True).split()
        spec = importlib.util.spec_from_file_location('verify_proton', recipe.with_name('verify-proton.py'))
        verify = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(verify)
        self.assertCountEqual(dlls, [name + '.dll' for name in verify.DXVK_DLLS])
        dxvk_patches = subprocess.check_output(['bash', '-c', 'source "$1"; echo "${_dxvk_patches[*]}"',
                                                'fixture', str(recipe)], text=True).split()
        ge_dxvk_patches = subprocess.check_output(['bash', '-c', 'source "$1"; echo "${_ge_dxvk_patches[*]}"',
                                                   'fixture', str(recipe)], text=True).split()
        self.assertEqual(dxvk_patches, [])
        self.assertEqual(len(ge_dxvk_patches), 7)

    def test_recipe_matches_all_pinned_sources_host_fex_and_local_digests(self):
        pins = json.loads((ROOT / 'sources.json').read_text())
        pin = pins['aurora-proton']
        fex = pins['fex-emu']
        self.assertEqual(pin['fex_commit'], fex['commit'])
        expected = {pin['archive_file'] + '::' + pin['source_url']: pin['sha256']}
        for kind, record in pin['extra_sources'].items():
            name = record['archive_file']
            if kind != 'restore-configure':
                name += '::' + record['source_url']
            expected[name] = record['sha256']
        expected[f"fex-{fex['commit']}.tar.gz::{fex['source_url']}"] = fex['sha256']
        for sub_name, sub_record in fex['extra_sources'].items():
            expected[f"{sub_name}-{sub_record['commit']}.tar.gz::{sub_record['source_url']}"] = sub_record['sha256']
        self.assertEqual(len(expected), 31)
        directory = ROOT / 'packages/aurora-proton'
        rows = subprocess.check_output(['bash', '-c', 'source "$1"; for i in "${!source[@]}"; do '
                                        'printf "%s %s\\n" "${source[$i]}" "${sha256sums[$i]}"; done',
                                        'fixture', str(directory / 'PKGBUILD')], text=True).splitlines()
        actual = dict(row.split() for row in rows)
        self.assertEqual({key: value for key, value in actual.items() if '::' in key},
                         {key: value for key, value in expected.items() if '::' in key})
        for name, digest in expected.items():
            self.assertEqual(actual.get(name), digest, name)
        for name, digest in actual.items():
            if '::' not in name:
                self.assertEqual(hashlib.sha256((directory / name).read_bytes()).hexdigest(), digest, name)
