"""The initramfs carries the USB4 router with the Type-C port controllers."""
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT/'packages/aurora-boot'


def sourced(array):
    script = f'source "$1"; printf "%s\\n" "${{{array}[@]}}"'
    return subprocess.run(['bash', '-c', script, 'test', str(BOOT/'90-aurora.conf')],
                          check=True, text=True, capture_output=True).stdout.split()


GUARDED_EXEC = ("Exec = /usr/bin/sh -c 'for preset in /etc/mkinitcpio.d/*.preset; do [ -e \"$preset\" ] && "
                "exec /usr/bin/mkinitcpio -P; done; echo \"No mkinitcpio presets: this system rebuilds its initramfs "
                "through its own boot loader hook.\"'")


class InitramfsModuleTests(unittest.TestCase):
    def test_usb4_router_comes_with_the_type_c_controllers(self):
        # The asahi hook carries tps6598x and sn201202x but not their router.
        hooks = sourced('HOOKS')
        self.assertEqual(hooks.index('aurora-usb4'), hooks.index('asahi') + 1)
        hook = [line.strip() for line in (BOOT/'aurora-usb4.install').read_text().splitlines()]
        self.assertIn("add_module 'thunderbolt_apple?'", hook)
        self.assertIn('install -Dm644 aurora-usb4.install "$pkgdir/usr/lib/initcpio/install/aurora-usb4"',
                      (BOOT/'PKGBUILD').read_text())
        config = (ROOT/'packages/linux-aurora/required-config').read_text().splitlines()
        self.assertIn('CONFIG_USB4_APPLE_SOC=m', config)

    def test_bolt_authorizes_usb4_pcie_tunnels_on_every_install(self):
        # The domain's security level is user: a device's PCIe tunnel waits for
        # bolt. Minimal installs have no desktop that pulls it in.
        line = next(line.strip() for line in (BOOT/'PKGBUILD').read_text().splitlines()
                    if line.strip().startswith('depends=('))
        self.assertIn('bolt', shlex.split(line[len('depends=('):-1]))
        image = (ROOT/'scripts/build-image').read_text()
        common = image[image.index('packages=(base '):image.index('\ncase $profile in')]
        self.assertIn(' bolt', common)

    def test_display_chain_and_pmp_come_before_the_root_is_unlocked(self):
        # The T6041 display gate waits 20 s for the PMP driver; on an encrypted
        # root, apple-pmp on the root filesystem arrives only after the passphrase.
        hooks = sourced('HOOKS')
        self.assertIn('aurora-display', hooks)
        self.assertLess(hooks.index('aurora-display'), hooks.index('sd-encrypt'))
        hook = [line.strip() for line in (BOOT/'aurora-display.install').read_text().splitlines()]
        for module in ('apple-pmp?', 'mux-apple-display-crossbar?', 'appledrm?'):
            self.assertIn(f"add_module '{module}'", hook)
        self.assertIn('install -Dm644 aurora-display.install "$pkgdir/usr/lib/initcpio/install/aurora-display"',
                      (BOOT/'PKGBUILD').read_text())
        self.assertIn('Target = usr/lib/initcpio/install/aurora-display',
                      (BOOT/'aurora-boot.hook').read_text().splitlines())
        config = (ROOT/'packages/linux-aurora/required-config').read_text().splitlines()
        for option in ('CONFIG_DRM_APPLE=m', 'CONFIG_APPLE_PMP=m'):
            self.assertIn(option, config)

    def test_modules_have_no_optional_suffix(self):
        # The systemd hook writes MODULES to modules-load.d unchanged, and
        # systemd-modules-load has no optional "name?" form.
        self.assertEqual([m for m in sourced('MODULES') if m.endswith('?')], [])

    def test_initramfs_is_rebuilt_when_the_boot_configuration_changes(self):
        hook = (BOOT/'aurora-boot.hook').read_text().splitlines()
        self.assertIn('Target = etc/mkinitcpio.conf.d/90-aurora.conf', hook)
        self.assertIn('Target = usr/lib/initcpio/install/aurora-usb4', hook)
        self.assertIn(GUARDED_EXEC, hook)
        pkgbuild = (BOOT/'PKGBUILD').read_text()
        self.assertIn("'aurora-boot.hook'", pkgbuild)
        self.assertIn('install -Dm644 aurora-boot.hook "$pkgdir/usr/share/libalpm/hooks/95-aurora-boot.hook"',
                      pkgbuild)

    def test_rebuild_hooks_skip_systems_without_presets(self):
        # Omarchy's limine-mkinitcpio has no /etc/mkinitcpio.d presets; a bare
        # `mkinitcpio -P` there prints "No presets found" and fails the hook.
        for hook_file in (BOOT/'aurora-boot.hook', ROOT/'packages/aurora-firmware/aurora-firmware.hook'):
            with self.subTest(hook=hook_file.name):
                exec_line = next(l for l in hook_file.read_text().splitlines() if l.startswith('Exec = '))
                self.assertEqual(exec_line, GUARDED_EXEC)
                argv = shlex.split(exec_line[len('Exec = '):])
                self.assertEqual(argv[:2], ['/usr/bin/sh', '-c'])
                with tempfile.TemporaryDirectory() as tmp:
                    tmp = Path(tmp)
                    presets, log = tmp/'mkinitcpio.d', tmp/'calls'
                    presets.mkdir()
                    fake = tmp/'mkinitcpio'
                    fake.write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
                    fake.chmod(0o755)
                    script = argv[2].replace('/etc/mkinitcpio.d', str(presets)).replace('/usr/bin/mkinitcpio', str(fake))
                    run = subprocess.run(['/bin/sh', '-c', script], capture_output=True, text=True)
                    self.assertEqual(run.returncode, 0)
                    self.assertFalse(log.exists())
                    self.assertIn('No mkinitcpio presets', run.stdout)
                    (presets/'linux-aurora.preset').write_text('PRESETS=(default)\n')
                    run = subprocess.run(['/bin/sh', '-c', script], capture_output=True, text=True)
                    self.assertEqual(run.returncode, 0)
                    self.assertEqual(log.read_text(), '-P\n')

    def test_static_device_nodes_are_ordered_before_udev_in_initramfs(self):
        # Arch's mkinitcpio systemd hook omits systemd-tmpfiles-setup-dev-early.service,
        # breaking the transitive ordering between kmod-static-nodes.service and
        # systemd-tmpfiles-setup-dev.service and racing /dev/btrfs-control creation
        # against udev's 64-btrfs.rules.
        dropin = [line.strip() for line in (BOOT/'10-aurora-kmod-static-nodes.conf').read_text().splitlines()]
        self.assertIn('[Unit]', dropin)
        self.assertIn('Wants=kmod-static-nodes.service', dropin)
        self.assertIn('After=kmod-static-nodes.service', dropin)
        pkgbuild = (BOOT/'PKGBUILD').read_text()
        self.assertIn("'10-aurora-kmod-static-nodes.conf'", pkgbuild)
        self.assertIn(
            'install -Dm644 10-aurora-kmod-static-nodes.conf '
            '"$pkgdir/usr/lib/systemd/system/systemd-tmpfiles-setup-dev.service.d/10-aurora-kmod-static-nodes.conf"',
            pkgbuild,
        )
        hook = (BOOT/'aurora-boot.hook').read_text().splitlines()
        self.assertIn(
            'Target = usr/lib/systemd/system/systemd-tmpfiles-setup-dev.service.d/10-aurora-kmod-static-nodes.conf',
            hook,
        )

    def test_early_kms_carries_t6050_dp_and_sn201202x_chain(self):
        # M4/M5 Type-C PD controllers (sn201202x) and T6050's DP PHY
        # (atc-t6050-dp) supply the external DCPs during early KMS coldplug.
        hook = [line.strip() for line in (BOOT/'aurora-early-kms.install').read_text().splitlines()]
        for module in ('i2c-pasemi-platform?', 'sn201202x?', 'atc-t6050-dp?'):
            self.assertIn(f"add_module '{module}'", hook)
        config = (ROOT/'packages/linux-aurora/required-config').read_text().splitlines()
        for option in ('CONFIG_TYPEC_SN201202X=m', 'CONFIG_PHY_APPLE_T6050_DP=m'):
            self.assertIn(option, config)
        coldplug = (BOOT/'aurora-early-kms').read_text()
        for pat in ('*Capple,*-dp-phy', '*Capple,*-combo-phy', '*Capple,*-dptx-phy', '*Capple,*-display-crossbar'):
            self.assertIn(pat, coldplug)

    def test_optional_module_globs_survive_nullglob(self):
        # Arch's systemd and sd-vconsole mkinitcpio hooks enable shopt -s nullglob
        # in the shared build-hook shell. Unquoted add_module foo? expands to zero
        # arguments and drops the module with "module not found: ''".
        driver = (
            'shopt -s extglob nullglob\n'
            'add_module() { printf "MOD:%s:%s\\n" "$#" "${1-}"; }\n'
            'add_binary() { :; }; add_file() { :; }; add_symlink() { :; }\n'
            'source "$1"; build\n'
        )
        for name, expected_count in (
            ('aurora-usb4.install', 3),
            ('aurora-display.install', 3),
            ('aurora-early-kms.install', 12),
        ):
            out = subprocess.run(
                ['bash', '-c', driver, 'test', str(BOOT/name)],
                check=True, text=True, capture_output=True, cwd='/',
            ).stdout.splitlines()
            self.assertEqual(len(out), expected_count, f'{name}: {out}')
            for line in out:
                _, argc, mod = line.split(':', 2)
                self.assertEqual(argc, '1', f'{name}: nullglob dropped argument in {line}')
                self.assertTrue(mod.endswith('?') and len(mod) > 1, f'{name}: bad module {mod!r}')


if __name__ == '__main__':
    unittest.main()
