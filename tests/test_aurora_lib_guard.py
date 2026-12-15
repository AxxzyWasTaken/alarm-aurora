import os
import pathlib
import subprocess
import tarfile
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
BOOT = ROOT / 'packages' / 'aurora-boot'


class AuroraLibGuardTests(unittest.TestCase):
    def test_packaging_wiring(self):
        hooks = subprocess.run(
            ['bash', '-c', 'source "$1"; printf "%s\\n" "${HOOKS[@]}"', 'test', str(BOOT / '90-aurora.conf')],
            check=True, capture_output=True, text=True,
        ).stdout.split()
        self.assertIn('aurora-lib-guard', hooks)

        pkgbuild = (BOOT / 'PKGBUILD').read_text()
        for line in (
            'install -Dm644 aurora-lib-guard.install "$pkgdir/usr/lib/initcpio/install/aurora-lib-guard"',
            'install -Dm644 aurora-lib-guard.hook "$pkgdir/usr/lib/initcpio/hooks/aurora-lib-guard"',
            'install -Dm755 aurora-lib-guard "$pkgdir/usr/libexec/aurora/aurora-lib-guard"',
            'install -Dm644 aurora-lib-guard.service "$pkgdir/usr/lib/aurora/initrd/aurora-lib-guard.service"',
            'install -Dm755 aurora-install-modules "$pkgdir/usr/bin/aurora-install-modules"',
        ):
            self.assertIn(line, pkgbuild)

        alpm_hook = (BOOT / 'aurora-boot.hook').read_text()
        for target in (
            'Target = usr/lib/initcpio/install/aurora-lib-guard',
            'Target = usr/lib/initcpio/hooks/aurora-lib-guard',
            'Target = usr/libexec/aurora/aurora-lib-guard',
            'Target = usr/lib/aurora/initrd/aurora-lib-guard.service',
        ):
            self.assertIn(target, alpm_hook)

        subprocess.run(['sh', '-n', str(BOOT / 'aurora-lib-guard')], check=True)
        subprocess.run(['bash', '-n', str(BOOT / 'aurora-lib-guard.install')], check=True)
        subprocess.run(['sh', '-n', str(BOOT / 'aurora-lib-guard.hook')], check=True)
        subprocess.run(['bash', '-n', str(BOOT / 'aurora-install-modules')], check=True)

    def test_repairs_clobbered_lib_directory(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / 'usr' / 'lib' / 'modules' / '7.3.0-existing').mkdir(parents=True)
            (root / 'usr' / 'lib' / 'ld-linux-aarch64.so.1').write_text('ldso')
            (root / 'usr' / 'lib' / 'modules' / '7.3.0-existing' / 'a.ko').write_text('a')
            (root / 'lib' / 'modules' / '7.3.0-new').mkdir(parents=True)
            (root / 'lib' / 'modules' / '7.3.0-new' / 'b.ko').write_text('b')
            (root / 'usr' / 'bin').mkdir(parents=True)
            (root / 'lib64').symlink_to('usr/lib')
            (root / 'bin').symlink_to('usr/bin')
            (root / 'sbin').symlink_to('usr/bin')

            env = dict(os.environ, AURORA_LIB_GUARD_NO_MOUNT='1')
            subprocess.run([str(BOOT / 'aurora-lib-guard'), str(root)], check=True, env=env)

            self.assertTrue((root / 'lib').is_symlink())
            self.assertEqual(os.readlink(root / 'lib'), 'usr/lib')
            self.assertTrue((root / 'usr' / 'lib' / 'modules' / '7.3.0-existing' / 'a.ko').is_file())
            self.assertTrue((root / 'usr' / 'lib' / 'modules' / '7.3.0-new' / 'b.ko').is_file())
            self.assertTrue((root / 'lib' / 'ld-linux-aarch64.so.1').is_file())

    def test_install_modules_preserves_lib_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            root = base / 'root'
            (root / 'usr' / 'lib' / 'modules' / '7.3.0-base').mkdir(parents=True)
            (root / 'usr' / 'lib' / 'ld-linux-aarch64.so.1').write_text('ldso')
            (root / 'lib').symlink_to('usr/lib')

            pkg = base / 'pkg'
            (pkg / 'lib' / 'modules' / '7.3.0-trap' / 'kernel').mkdir(parents=True)
            (pkg / 'lib' / 'modules' / '7.3.0-trap' / 'kernel' / 'x.ko').write_text('x')
            archive = base / 'mods.tar.gz'
            with tarfile.open(archive, 'w:gz') as tf:
                tf.add(pkg / 'lib' / 'modules' / '7.3.0-trap', arcname='lib/modules/7.3.0-trap')

            subprocess.run(
                [str(BOOT / 'aurora-install-modules'), '--root', str(root), '--no-depmod', str(archive)],
                check=True,
            )
            self.assertTrue((root / 'lib').is_symlink())
            self.assertEqual(os.readlink(root / 'lib'), 'usr/lib')
            self.assertTrue((root / 'usr' / 'lib' / 'modules' / '7.3.0-trap' / 'kernel' / 'x.ko').is_file())

            for bad_kver in ('..', '.', 'a/b'):
                proc = subprocess.run(
                    [str(BOOT / 'aurora-install-modules'), '--root', str(root), '--no-depmod', str(archive), bad_kver],
                    capture_output=True, text=True,
                )
                self.assertNotEqual(proc.returncode, 0, msg=f'expected rejection for kver={bad_kver}')
            self.assertTrue((root / 'usr' / 'lib' / 'modules' / '7.3.0-base').is_dir())
            self.assertTrue((root / 'lib').is_symlink())

    def test_copy_collision_preserves_broken_dir_and_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            (root / 'usr' / 'lib').mkdir(parents=True)
            (root / 'usr' / 'lib' / 'ld-linux-aarch64.so.1').write_text('ldso')
            (root / 'usr' / 'lib' / 'conflict').write_text('regular-file')
            (root / 'lib' / 'conflict').mkdir(parents=True)
            (root / 'lib' / 'conflict' / 'important.ko').write_text('keep')
            (root / 'usr' / 'bin').mkdir(parents=True)
            (root / 'lib64').symlink_to('usr/lib')
            (root / 'bin').symlink_to('usr/bin')
            (root / 'sbin').symlink_to('usr/bin')

            env = dict(os.environ, AURORA_LIB_GUARD_NO_MOUNT='1')
            proc = subprocess.run(
                [str(BOOT / 'aurora-lib-guard'), str(root)],
                capture_output=True, text=True, env=env,
            )
            self.assertNotEqual(proc.returncode, 0)
            self.assertTrue((root / 'lib').is_dir())
            self.assertFalse((root / 'lib').is_symlink())
            self.assertTrue((root / 'lib' / 'conflict' / 'important.ko').is_file())
            self.assertEqual((root / 'usr' / 'lib' / 'conflict').read_text(), 'regular-file')


if __name__ == '__main__':
    unittest.main()
