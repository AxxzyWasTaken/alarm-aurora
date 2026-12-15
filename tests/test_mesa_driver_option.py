"""Verify ALARM Mesa PKGBUILDs select canonical aurora/asahi driver options and asahi_clc paths."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MesaDriverOptionTests(unittest.TestCase):
    def test_host_pkgbuild_selects_driver_and_clc_path(self):
        text = (ROOT / "packages/mesa-aurora/PKGBUILD").read_text()
        self.assertIn("if [[ -d mesa/src/aurora/clc ]]; then", text)
        self.assertIn("_drv=aurora", text)
        self.assertIn("_clc=src/aurora/clc/asahi_clc", text)
        self.assertIn('-Dgallium-drivers=${_drv},', text)
        self.assertIn('-Dvulkan-drivers=${_drv},', text)
        self.assertIn('-Dgallium-drivers=${_drv},zink,softpipe', text)
        self.assertIn('-Dvulkan-drivers=${_drv},swrast', text)
        self.assertIn('_meson mesa build "${_build_options[@]}"', text)

    def test_fex_guest_pkgbuild_selects_driver_and_clc_path(self):
        text = (ROOT / "packages/mesa-aurora-fex-guest/PKGBUILD").read_text()
        self.assertIn("if [[ -d src/aurora/clc ]]; then", text)
        self.assertIn("drv=aurora", text)
        self.assertIn("clc=src/aurora/clc/asahi_clc", text)
        self.assertIn('-Dgallium-drivers="${drv},', text)
        self.assertIn('-Dvulkan-drivers="${drv},', text)
        self.assertNotIn("-Dgallium-drivers=asahi", text)
        self.assertNotIn("-Dvulkan-drivers=asahi", text)

    def test_host_options_rewrite_under_strict_mode(self):
        script = (
            "set -euo pipefail; "
            '_options=(-Dplatforms=x11,wayland -Dgallium-drivers=asahi,radeonsi -Dvulkan-drivers=asahi,amd); '
            'local_drv=asahi; local_clc=src/asahi/clc/asahi_clc; '
            'if [[ -d mesa/src/aurora/clc ]]; then local_drv=aurora; local_clc=src/aurora/clc/asahi_clc; fi; '
            '_build_options=("${_options[@]/#-Dgallium-drivers=asahi,/-Dgallium-drivers=${local_drv},}"); '
            '_build_options=("${_build_options[@]/#-Dvulkan-drivers=asahi,/-Dvulkan-drivers=${local_drv},}"); '
            'printf "%s\\n" "${_build_options[@]}" "$local_clc"'
        )
        for subdir, drv, clc in [
            ("mesa/src/asahi/clc", "asahi", "src/asahi/clc/asahi_clc"),
            ("mesa/src/aurora/clc", "aurora", "src/aurora/clc/asahi_clc"),
        ]:
            with self.subTest(layout=subdir), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / subdir).mkdir(parents=True)
                out = subprocess.check_output(["bash", "-c", script], cwd=tmp, text=True).splitlines()
                self.assertEqual(
                    out,
                    [
                        "-Dplatforms=x11,wayland",
                        f"-Dgallium-drivers={drv},radeonsi",
                        f"-Dvulkan-drivers={drv},amd",
                        clc,
                    ],
                )


if __name__ == "__main__":
    unittest.main()
