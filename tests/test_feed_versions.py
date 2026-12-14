"""A changed archive must advance pacman's version at publish and deploy time."""
import hashlib
import io
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/check-feed-versions.py'
A = 'a' * 64
B = 'b' * 64


def archive(path, entries):
    with tarfile.open(path, 'w:gz') as tar:
        for name, text in entries:
            data = text.encode()
            member = tarfile.TarInfo(name)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return hashlib.sha256(path.read_bytes()).hexdigest()


class FeedVersions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.count = self.root / 'changes.txt'

    def db(self, name, rows):
        entries = []
        for package, version, digest in rows:
            desc = f'%NAME%\n{package}\n\n%VERSION%\n{version}\n\n'
            if digest is not None:
                desc += f'%SHA256SUM%\n{digest}\n\n'
            entries.append((f'{package}-{version}/desc', desc))
        path = self.root / name
        archive(path, entries)
        return path

    def check(self, old, new, *flags):
        return subprocess.run([sys.executable, str(SCRIPT), '--old', old, '--new', new,
                               '--changes-output', self.count, *flags], capture_output=True, text=True)

    def test_live_channel_rebuild_blocks_even_when_other_packages_advance(self):
        old = self.db('old', [('linux-aurora', '7.3-61', A), ('topbar', '44.71-2', A)])
        new = self.db('new', [('linux-aurora', '7.3-61', B), ('topbar', '44.74-1', B)])
        for flags in ([], ['--allow-downgrade']):
            result = self.check(old, new, *flags)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('REBUILD linux-aurora', result.stderr)
            self.assertNotIn('REBUILD topbar', result.stderr)
            self.assertFalse(self.count.exists())

    def test_pacman_equivalent_versions(self):
        old = self.db('old', [('aura', '1:2.0-01', A)])
        new = self.db('new', [('aura', '1:2.0-1', B)])
        self.assertIn('REBUILD aura', self.check(old, new).stderr)

    def test_presign_compares_actual_archive_bytes(self):
        path = self.root / 'packages'
        path.mkdir()
        digest = archive(path / 'aura-2-1-aarch64.pkg.tar.gz',
                         [('.PKGINFO', 'pkgname = aura\npkgver = 2-1\n'), ('boot', 'changed')])
        old = self.db('old', [('aura', '2-1', A)])
        self.assertIn(digest, self.check(old, path).stderr)
        same = self.db('same', [('aura', '2-1', digest)])
        self.assertEqual(self.check(same, path).returncode, 0)
        self.assertEqual(self.count.read_text(), '0\n')

    def test_new_removed_and_version_increase(self):
        old = self.db('old', [('old', '1-1', A), ('aura', '2-1', A)])
        new = self.db('new', [('new', '1-1', B), ('aura', '2-2', B)])
        self.assertEqual(self.check(old, new).returncode, 0)
        self.assertEqual(self.count.read_text(), '3\n')

    def test_rollback_requires_explicit_permission(self):
        old = self.db('old', [('aura', '2-2', B)])
        new = self.db('new', [('aura', '2-1', A)])
        self.assertIn('DOWNGRADE aura', self.check(old, new).stderr)
        self.assertEqual(self.check(old, new, '--allow-downgrade').returncode, 0)

    def test_missing_invalid_and_ambiguous_records_fail(self):
        old = self.db('old', [('aura', '2-1', A)])
        for rows in ([('aura', '2-1', None)], [('aura', '2-1', 'bad')],
                     [('aura', '2-1', A), ('aura', '2-2', B)]):
            with self.subTest(rows=rows):
                self.assertNotEqual(self.check(old, self.db('new', rows)).returncode, 0)
