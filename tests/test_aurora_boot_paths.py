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


    def test_uboot_carries_the_source_key_update_aura_orders_by(self):
        # update-aura's uboot_source() reads -aurora-src.<UTC commit time>-g<commit> from the banner.
        text = (ROOT / 'packages/uboot-aurora/PKGBUILD').read_text()
        prepare = text.split('prepare() {\n', 1)[1].split('\n}\n', 1)[0]
        self.assertIn('[[ $(git rev-parse HEAD) == "$_commit" ]]\n', prepare)
        self.assertIn("printf -- '-aurora-src.%s-g%.12s", prepare)
        self.assertIn('"$(TZ=UTC0 git log -1 --format=%cd --date=format-local:%Y%m%d%H%M%S)" "$_commit" > .scmversion',
                      prepare)
        build = text.split('build() {\n', 1)[1].split('\n}\n', 1)[0]
        self.assertLess(build.index('SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)\n  export SOURCE_DATE_EPOCH\n'),
                        build.index('apple_m1_defconfig'))

if __name__ == '__main__':
    unittest.main()
