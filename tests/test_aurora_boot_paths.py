# SPDX-License-Identifier: MIT
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class AuroraBootPayloadPathsTests(unittest.TestCase):
    def test_aura_installs_under_aurora_boot_with_legacy_symlinks(self):
        text = (ROOT / 'packages/aura/PKGBUILD').read_text()
        self.assertIn('install -Dm644 aura/build/aura.bin "$pkgdir/usr/lib/aurora-boot/aura.bin"\n', text)
        self.assertIn('ln -s ../aurora-boot/aura.bin "$pkgdir/usr/lib/asahi-boot/m1n1.bin"\n', text)
        self.assertIn('ln -s ../aurora-boot/aura.bin "$pkgdir/usr/lib/m1n1-neo/m1n1.bin"\n', text)

    def test_uboot_installs_under_aurora_boot_with_legacy_symlinks(self):
        text = (ROOT / 'packages/uboot-aurora/PKGBUILD').read_text()
        self.assertIn('install -Dm644 u-boot/build-aurora/u-boot-nodtb.bin '
                      '"$pkgdir/usr/lib/aurora-boot/u-boot-nodtb.bin"\n', text)
        self.assertIn('ln -s ../aurora-boot/u-boot-nodtb.bin '
                      '"$pkgdir/usr/lib/asahi-boot/u-boot-nodtb.bin"\n', text)
        self.assertIn('ln -s ../aurora-boot/u-boot-nodtb.bin '
                      '"$pkgdir/usr/lib/asahi-boot-j700/u-boot-nodtb.bin"\n', text)


if __name__ == '__main__':
    unittest.main()
