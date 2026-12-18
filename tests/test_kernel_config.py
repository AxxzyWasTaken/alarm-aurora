from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
KERNEL = ROOT / 'packages/linux-aurora'
# Desktop images unlock a LUKS root, run Bluetooth and a firewall, read exFAT
# media and take generic HID input. A kernel without any of these must not ship.
REQUIRED = ('DM_CRYPT', 'DM_INTEGRITY', 'BT', 'NF_TABLES', 'EXFAT_FS', 'HID_GENERIC')
# Apple N1 radio drivers: required whenever the pinned source defines them.
RADIOS = ('APPLE_CENTAURI', 'APPLE_CENTAURI_T6050', 'APPLE_CENTAURI_T6050_WIFI', 'BT_CENTAURI', 'BT_HCICENTAURI')


def values(path):
    result = {}
    for line in path.read_text().splitlines():
        found = re.match(r'(CONFIG_[A-Za-z0-9_]+)=(.*)$', line)
        if found:
            result[found[1]] = found[2]
        found = re.match(r'# (CONFIG_[A-Za-z0-9_]+) is not set$', line)
        if found:
            result[found[1]] = 'n'
    return result


class KernelConfigTests(unittest.TestCase):
    def test_full_config_keeps_the_desktop_requirements(self):
        config = values(KERNEL / 'config')
        for option in REQUIRED:
            with self.subTest(option=option):
                self.assertIn(config.get('CONFIG_' + option, 'n'), ('y', 'm'))
        self.assertEqual(config.get('CONFIG_RUST'), 'y')

    def test_xhci_pci_is_a_module_aurora_firmware_loads(self):
        # Built in, xhci-pci probes the ASMedia controller before its vendor
        # firmware is reachable; aurora-firmware loads the module after the handoff.
        config = values(KERNEL / 'config')
        # USB_XHCI_PCI has no prompt: it is a module only when the xHCI core is one.
        self.assertEqual(config.get('CONFIG_USB_XHCI_HCD'), 'm')
        self.assertEqual(config.get('CONFIG_USB_XHCI_PCI'), 'm')
        self.assertEqual(config.get('CONFIG_USB_XHCI_PCI_ASMEDIA'), 'y')
        self.assertIn("grep -qx 'CONFIG_USB_XHCI_PCI=m' build/base/.config", (KERNEL / 'PKGBUILD').read_text())

    def test_sched_ext_is_enabled(self):
        config = values(KERNEL / 'config')
        self.assertEqual(config.get('CONFIG_SCHED_CLASS_EXT'), 'y')
        self.assertEqual(config.get('CONFIG_DEBUG_INFO_BTF'), 'y')
        self.assertEqual(config.get('CONFIG_BPF_SYSCALL'), 'y')
        self.assertEqual(config.get('CONFIG_BPF_JIT'), 'y')
        self.assertIn("grep -qx 'CONFIG_SCHED_CLASS_EXT=y' build/base/.config", (KERNEL / 'PKGBUILD').read_text())

    def test_attestation_and_secure_uki_require_builtins(self):
        recipe = KERNEL / 'PKGBUILD'
        self.assertIn('_check_attestation_config build/base/.config || return 1', recipe.read_text())
        config = (KERNEL / 'config').read_text()

        def check(path):
            return subprocess.run(
                ['bash', '-c', 'source "$1" && _check_attestation_config "$2"',
                 'check', str(recipe), str(path)],
                capture_output=True, text=True, timeout=10)

        result = check(KERNEL / 'config')
        self.assertEqual(result.returncode, 0, result.stderr)
        with tempfile.TemporaryDirectory() as directory:
            resolved = Path(directory) / 'config'
            for option in ('EFI', 'EFI_STUB', 'PROC_FS', 'SYSCTL', 'IOMMU_DMA',
                           'TCG_TPM', 'TCG_TIS', 'SECURITYFS', 'MODULE_SIG',
                           'MODULE_SIG_ALL', 'KEXEC_SIG', 'IMA', 'IMA_ARCH_POLICY',
                           'IMA_SECURE_AND_OR_TRUSTED_BOOT', 'IMA_NG_TEMPLATE',
                           'IMA_DEFAULT_HASH_SHA256', 'IMA_READ_POLICY'):
                with self.subTest(option=option):
                    name = 'CONFIG_' + option
                    self.assertIn(name + '=y\n', config)
                    resolved.write_text(config.replace(name + '=y\n', name + '=m\n'))
                    result = check(resolved)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(name, result.stderr)
            resolved.write_text(config.replace('CONFIG_IMA_MEASURE_PCR_IDX=10\n',
                                               'CONFIG_IMA_MEASURE_PCR_IDX=11\n'))
            result = check(resolved)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('PCR 10', result.stderr)

    def test_hardware_has_one_source(self):
        recipe = (KERNEL / 'PKGBUILD').read_text()
        self.assertIn('arch/arm64/configs/asahi.config', recipe)
        self.assertNotIn('common.config', recipe)
        self.assertFalse((KERNEL / 'common.config').exists())

    def test_build_starts_from_the_full_config_and_checks_requirements(self):
        recipe = (KERNEL / 'PKGBUILD').read_text()
        self.assertIn('cp ../config build/base/.config', recipe)
        self.assertNotIn(' defconfig\n', recipe)
        found = re.search(r'for option in ([A-Z0-9_ ]+); do\n\s+grep -Eqx "CONFIG_\$\{option\}=\[ym\]"', recipe)
        self.assertIsNotNone(found)
        self.assertEqual(set(found[1].split()), set(REQUIRED))

    def test_build_requires_the_n1_radio_drivers_the_source_defines(self):
        recipe = (KERNEL / 'PKGBUILD').read_text()
        found = re.search(r'for option in ([A-Z0-9_ ]+); do\n'
                          r'\s+grep -rqx --include=\'Kconfig\*\' "config \$\{option\}" drivers \|\| continue\n'
                          r'\s+grep -Eqx "CONFIG_\$\{option\}=\[ym\]" build/base/\.config', recipe)
        self.assertIsNotNone(found)
        self.assertEqual(set(found[1].split()), set(RADIOS))


if __name__ == '__main__':
    unittest.main()
