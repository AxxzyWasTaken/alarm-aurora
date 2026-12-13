"""aurora-cec packages HDMI-CEC control and is pulled in by aurora-boot."""
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packages/aurora-cec'


class CecPackageTests(unittest.TestCase):
    def test_pkgbuild_pins_aurora_platform_and_runs_unit_tests(self):
        pin = json.loads((ROOT / 'sources.json').read_text())['aurora-cec']
        recipe = (PACKAGE / 'PKGBUILD').read_text()
        self.assertIn(f"_commit={pin['commit']}", recipe)
        self.assertIn(pin['sha256'], recipe)
        self.assertRegex(recipe, rf"(?m)^pkgver={re.escape(pin['version'])}$")
        self.assertIn("'v4l-utils'", recipe)
        self.assertIn('python3 -m unittest tests.test_cec', recipe)
        self.assertIn('install-cec', recipe)
        self.assertIn('enable aurora-cec-sleep.service', recipe)
        self.assertNotIn('0001-cec-mixed-adapters.patch', recipe)
        self.assertFalse((PACKAGE / '0001-cec-mixed-adapters.patch').exists())

    def test_install_script_presets_and_disables_sleep_unit(self):
        script = (PACKAGE / 'aurora-cec.install').read_text()
        self.assertIn('systemctl --preset-mode=enable-only preset aurora-cec-sleep.service', script)
        self.assertIn('systemctl disable aurora-cec-sleep.service', script)

    def test_aurora_boot_requires_aurora_cec(self):
        boot = (ROOT / 'packages/aurora-boot/PKGBUILD').read_text()
        self.assertIn("'aurora-cec'", boot)


if __name__ == '__main__':
    unittest.main()
