import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class AuraStage1Tests(unittest.TestCase):
    def test_stage1_commit_matches_sources_json(self):
        stage1 = json.loads((ROOT / 'sources.json').read_text())['aura']['extra_sources']['aura-stage1']['commit']
        text = (ROOT / 'packages/aura/PKGBUILD').read_text()
        self.assertIn(f'_stage1_commit={stage1}\n', text)

    def test_canonical_stage1_release_is_vendored_and_verified(self):
        release = json.loads((ROOT / 'sources.json').read_text())['aura']['extra_sources']['aura-stage1-release']
        self.assertEqual(release['release_tag'], 'v1.0.0b23')
        self.assertEqual(release['archive_file'], 'aura-1.0.0b23-stage1.zip')
        text = (ROOT / 'packages/aura/PKGBUILD').read_text()
        self.assertIn(f"_stage1_release_tag={release['release_tag']}\n", text)
        self.assertIn(f'_stage1_release_zip="{release["archive_file"]}"\n', text)
        self.assertIn(f"_stage1_release_sha256='{release['sha256']}'\n", text)
        self.assertIn(f"'{release['sha256']}'", text)
        self.assertIn('noextract=("$_stage1_release_zip")', text)

        build = text.split('\nbuild() {\n', 1)[1].split('\n}\n', 1)[0]
        self.assertIn('python3 -m zipfile -e "$srcdir/$_stage1_release_zip" "$srcdir/stage1-release"', build)
        for member, name, var in (
            ('aura.bin', 'aura-raw.bin', '_stage1_raw_sha256'),
            ('aura.macho', 'aura.macho', '_stage1_macho_sha256'),
            ('aura-boot.macho', 'aura-boot.macho', '_stage1_boot_macho_sha256'),
        ):
            expected = release['files'][name]
            self.assertEqual(expected['member'], member)
            with self.subTest(name=name):
                self.assertIn(f"{var}='{expected['sha256']}'\n", text)
                self.assertIn(f'install -Dm644 "$srcdir/stage1-release/{member}" "$srcdir/stage1/{name}"', build)
                self.assertNotIn(f'install -Dm644 build/{member} "$srcdir/stage1/{name}"', build)

        package = text.split('\npackage() {\n', 1)[1].split('\n}\n', 1)[0]
        self.assertIn('sha256sum -c -', package)
        for name, var in (
            ('aura-raw.bin', '_stage1_raw_sha256'),
            ('aura.macho', '_stage1_macho_sha256'),
            ('aura-boot.macho', '_stage1_boot_macho_sha256'),
        ):
            with self.subTest(installed=name):
                self.assertIn(f'install -Dm644 stage1/{name} "$pkgdir/usr/share/aura/stage1/{name}"', package)
                self.assertIn(f'${var}  $pkgdir/usr/share/aura/stage1/{name}', package)

    def test_stage1_hash_check_rejects_mismatch_and_accepts_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            stage1_dir = Path(tmp) / 'usr/share/aura/stage1'
            stage1_dir.mkdir(parents=True)
            manifest_lines = []
            for name, payload in (('aura-raw.bin', b'raw'), ('aura.macho', b'macho'), ('aura-boot.macho', b'boot')):
                p = stage1_dir / name
                p.write_bytes(payload)
                manifest_lines.append(f'{hashlib.sha256(payload).hexdigest()}  {p}\n')
            manifest = ''.join(manifest_lines)
            ok = subprocess.run(['sha256sum', '-c', '-'], input=manifest, text=True, capture_output=True)
            self.assertEqual(ok.returncode, 0, ok.stderr)
            (stage1_dir / 'aura-raw.bin').write_bytes(b'rebuilt-with-different-flags')
            bad = subprocess.run(['sha256sum', '-c', '-'], input=manifest, text=True, capture_output=True)
            self.assertNotEqual(bad.returncode, 0)

    def test_secure_stage1_has_a_throwaway_key_and_ships_with_its_tools(self):
        text = (ROOT / 'packages/aura/PKGBUILD').read_text()
        build = text.split('\nbuild() {\n', 1)[1].split('\n}\n', 1)[0]
        parts = build.split('make clean')
        self.assertEqual(len(parts), 3)
        secure = parts[1]
        self.assertIn('secboot_sign.pubkey(os.urandom(32))', secure)
        self.assertIn('SECBOOT=audit SECBOOT_FLAVOUR=secure SECBOOT_PUBKEY="$srcdir/stage1/nobody.pub"', secure)
        self.assertIn('install -Dm644 build/aura.bin "$srcdir/stage1/aura-secure-raw.bin"', secure)
        self.assertIn('install -Dm644 build/aura-boot.macho "$srcdir/stage1/aura-secure-boot.macho"', secure)
        self.assertIn('ESP_STAGE2=1', parts[2])
        package = text.split('\npackage() {\n', 1)[1].split('\n}\n', 1)[0]
        self.assertIn('install -Dm644 stage1/aura-secure-raw.bin "$pkgdir/usr/share/aura/stage1/aura-secure-raw.bin"', package)
        self.assertIn('install -Dm644 stage1/aura-secure-boot.macho "$pkgdir/usr/share/aura/stage1/aura-secure-boot.macho"', package)
        self.assertNotIn('nobody.pub', package)
        for tool in ('fill_stage1_config.py', 'secboot_sign.py', 'macho_boot_object.py'):
            self.assertIn(tool, package)
        self.assertIn('install -Dm644 aura-stage1/tools/recovery/enroll-stage1.sh "$pkgdir/usr/share/aura/tools/enroll-stage1.sh"', package)


if __name__ == '__main__':
    unittest.main()
