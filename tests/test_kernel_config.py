"""The recipe packages the kernel aurora-silicon/linux builds once for every distribution."""
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
KERNEL = ROOT / 'packages/linux-aurora'
RECIPE = (KERNEL / 'PKGBUILD').read_text()
# Desktop images unlock a LUKS root, run Bluetooth and a firewall, read exFAT media and take generic
# HID input. IMA and the TPM driver start before modules. The Apple N1 radios need their drivers.
REQUIRED = (
    'RUST', 'SCHED_CLASS_EXT', 'DM_CRYPT', 'DM_INTEGRITY', 'BT', 'NF_TABLES', 'EXFAT_FS', 'HID_GENERIC',
    'EFI', 'EFI_STUB', 'PROC_FS', 'SYSCTL', 'IOMMU_DMA', 'TCG_TPM', 'TCG_TIS', 'SECURITYFS', 'MODULE_SIG',
    'MODULE_SIG_ALL', 'KEXEC_SIG', 'IMA', 'IMA_ARCH_POLICY', 'IMA_SECURE_AND_OR_TRUSTED_BOOT', 'IMA_NG_TEMPLATE',
    'IMA_DEFAULT_HASH_SHA256', 'IMA_READ_POLICY', 'APPLE_CENTAURI', 'APPLE_CENTAURI_T6050',
    'APPLE_CENTAURI_T6050_WIFI', 'BT_CENTAURI', 'BT_HCICENTAURI', 'SECURITY_APPARMOR',
)


class KernelConfigTests(unittest.TestCase):
    def setUp(self):
        self.lines = (KERNEL / 'required-config').read_text().splitlines()

    def test_required_options(self):
        config = dict(re.fullmatch(r'CONFIG_(\w+)=(.+)', line).groups() for line in self.lines)
        self.assertLessEqual(set(REQUIRED), set(config))
        self.assertEqual(config['IMA_MEASURE_PCR_IDX'], '10')
        # Built in, xhci-pci probes the ASMedia controller before its vendor
        # firmware is reachable; aurora-firmware loads the module after the handoff.
        self.assertEqual((config['USB_XHCI_HCD'], config['USB_XHCI_PCI'], config['USB_XHCI_PCI_ASMEDIA']),
                         ('m', 'm', 'y'))
        self.assertEqual((config['DRM_AURORA'], config['DRM_ASAHI']), ('m', 'm'))

    def build(self, **change):
        """Run the recipe's build() on a small archive."""
        with tempfile.TemporaryDirectory() as directory:
            values = dict(re.findall(r'^(_commit|_auroraver|_aurorarel)=(.*)$', RECIPE, re.M))
            release = f"{values['_auroraver'].replace('rc', '-rc')}-aurora{values['_aurorarel']}"
            files = {'source.commit': values['_commit'], 'kernel.release': release,
                     'config': '\n'.join(self.lines + ['CONFIG_OTHER=y'])}
            files.update(change)
            archive = Path(directory) / f'kernel-dist-{release}'
            archive.mkdir()
            for name, text in files.items():
                (archive / name).write_text(text + '\n')
            (Path(directory) / 'required-config').write_text('\n'.join(self.lines) + '\n')
            return subprocess.run(
                ['bash', '-c', 'source "$1"; make() { echo "make $*"; }; srcdir=$2; build', '-',
                 str(KERNEL / 'PKGBUILD'), directory], capture_output=True, text=True, timeout=10)

    def test_build_accepts_only_the_pinned_archive_with_every_required_option(self):
        result = self.build()
        self.assertEqual((result.returncode, result.stdout),
                         (0, 'make -C aurora-userpages/tools/aurora-userpages\n'), result.stderr)
        for change, message in (({'source.commit': 'f' * 40}, 'f' * 40), ({'kernel.release': '7.0.0-aurora9'}, '7.0.0-aurora9')):
            with self.subTest(change=change):
                result = self.build(**change)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
        for line in self.lines:
            with self.subTest(option=line):
                result = self.build(config='\n'.join(set(self.lines) - {line}))
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(line, result.stderr)

    def test_signed_modules_are_packaged_unchanged(self):
        self.assertIn("\noptions=('!strip')\n", RECIPE)
        self.assertNotIn('modules_install', RECIPE)
        self.assertNotRegex(RECIPE, r'(?m)^\s*(strip|zstd|xz)\b')


if __name__ == '__main__':
    unittest.main()
