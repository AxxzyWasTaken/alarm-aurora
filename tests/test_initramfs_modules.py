"""The initramfs carries the USB4 router with the Type-C port controllers."""
from pathlib import Path
import shlex
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT/'packages/aurora-boot'


def sourced(array):
    script = f'source "$1"; printf "%s\\n" "${{{array}[@]}}"'
    return subprocess.run(['bash', '-c', script, 'test', str(BOOT/'90-aurora.conf')],
                          check=True, text=True, capture_output=True).stdout.split()


class InitramfsModuleTests(unittest.TestCase):
    def test_usb4_router_comes_with_the_type_c_controllers(self):
        # The asahi hook carries tps6598x and sn201202x but not their router.
        hooks = sourced('HOOKS')
        self.assertEqual(hooks.index('aurora-usb4'), hooks.index('asahi') + 1)
        hook = [line.strip() for line in (BOOT/'aurora-usb4.install').read_text().splitlines()]
        self.assertIn('add_module thunderbolt_apple?', hook)
        self.assertIn('install -Dm644 aurora-usb4.install "$pkgdir/usr/lib/initcpio/install/aurora-usb4"',
                      (BOOT/'PKGBUILD').read_text())
        config = (ROOT/'packages/linux-aurora/config').read_text().splitlines()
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
            self.assertIn(f'add_module {module}', hook)
        self.assertIn('install -Dm644 aurora-display.install "$pkgdir/usr/lib/initcpio/install/aurora-display"',
                      (BOOT/'PKGBUILD').read_text())
        self.assertIn('Target = usr/lib/initcpio/install/aurora-display',
                      (BOOT/'aurora-boot.hook').read_text().splitlines())
        config = (ROOT/'packages/linux-aurora/config').read_text().splitlines()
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
        self.assertIn('Exec = /usr/bin/mkinitcpio -P', hook)
        pkgbuild = (BOOT/'PKGBUILD').read_text()
        self.assertIn("'aurora-boot.hook'", pkgbuild)
        self.assertIn('install -Dm644 aurora-boot.hook "$pkgdir/usr/share/libalpm/hooks/95-aurora-boot.hook"',
                      pkgbuild)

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
            self.assertIn(f'add_module {module}', hook)
        config = (ROOT/'packages/linux-aurora/config').read_text().splitlines()
        for option in ('CONFIG_TYPEC_SN201202X=m', 'CONFIG_PHY_APPLE_T6050_DP=m'):
            self.assertIn(option, config)
        coldplug = (BOOT/'aurora-early-kms').read_text()
        for pat in ('*Capple,*-dp-phy', '*Capple,*-combo-phy', '*Capple,*-dptx-phy', '*Capple,*-display-crossbar'):
            self.assertIn(pat, coldplug)


if __name__ == '__main__':
    unittest.main()
