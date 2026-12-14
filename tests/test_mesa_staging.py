"""Exercise the install boundaries of the native and guest Mesa recipes."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MesaStaging(unittest.TestCase):
    def run_recipe(self, package, script):
        recipe = ROOT / 'packages' / package / 'PKGBUILD'
        with tempfile.TemporaryDirectory() as work:
            subprocess.run(['bash', '-ec', 'srcdir=$PWD\nCARCH=aarch64\nsource "$1"\n' + script,
                            'test', str(recipe)], cwd=work, check=True)

    def test_native_rebuild_discards_old_install(self):
        self.run_recipe('mesa-aurora', r"""
            ninja() { :; }
            meson() {
                [[ $1 == install ]] || return 0
                mkdir -p "$DESTDIR/usr/lib"
                touch "$DESTDIR/usr/lib/libvulkan_aurora.so"
            }
            mkdir -p mesa-stage/usr/share/vulkan/icd.d
            touch mesa-stage/usr/share/vulkan/icd.d/asahi_icd.aarch64.json
            build
            test -f mesa-stage/usr/lib/libvulkan_aurora.so
            test ! -e mesa-stage/usr/share/vulkan/icd.d/asahi_icd.aarch64.json
        """)

    def test_guest_rebuild_keeps_both_new_architectures(self):
        self.run_recipe('mesa-aurora-fex-guest', r"""
            uname() { echo x86_64; }
            ninja() { :; }
            meson() {
                [[ $1 == install ]] || return 0
                local lib=lib
                if [[ $3 == b32 ]]; then lib=lib32; fi
                mkdir -p "$DESTDIR/usr/$lib"
                touch "$DESTDIR/usr/$lib/libvulkan_aurora.so"
            }
            mkdir -p "mesa-$_commit" layer/usr/lib
            touch layer/usr/lib/libvulkan_asahi.so
            build
            test -f "$srcdir/layer/usr/lib/libvulkan_aurora.so"
            test -f "$srcdir/layer/usr/lib32/libvulkan_aurora.so"
            test ! -e "$srcdir/layer/usr/lib/libvulkan_asahi.so"
        """)

    def test_vulkan_split_only_ships_selected_drivers(self):
        self.run_recipe('mesa-aurora', r"""
            pkgdir=$PWD/pkg
            icds=usr/share/vulkan/icd.d
            mkdir -p mesa-stage/usr/lib "mesa-stage/$icds"
            for drv in asahi aurora radeon intel intel_hasvk nouveau; do
                touch "mesa-stage/usr/lib/libvulkan_$drv.so" "mesa-stage/$icds/${drv}_icd.aarch64.json"
            done
            package_vulkan-aurora
            test ! -e "$pkgdir/usr/lib/libvulkan_asahi.so"
            test ! -e "$pkgdir/$icds/asahi_icd.aarch64.json"
            for drv in aurora radeon intel intel_hasvk nouveau; do
                test -f "$pkgdir/usr/lib/libvulkan_$drv.so"
                test -f "$pkgdir/$icds/${drv}_icd.aarch64.json"
            done
            rm mesa-stage/usr/lib/libvulkan_aurora.so
            pkgdir=$PWD/legacy
            package_vulkan-aurora
            test -f "$pkgdir/$icds/asahi_icd.aarch64.json"
            test ! -e "$pkgdir/$icds/aurora_icd.aarch64.json"
            rm "mesa-stage/$icds/asahi_icd.aarch64.json"
            pkgdir=$PWD/missing
            if package_vulkan-aurora 2>/dev/null; then exit 1; fi
        """)


if __name__ == '__main__':
    unittest.main()
