import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('check_mesa_patches', ROOT / 'scripts/check-mesa-patches.py')
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class MesaPatchTests(unittest.TestCase):
    def test_recipes_list_the_radv_pad_patch(self):
        for name in check.RECIPES:
            names = [path.name for path in check.recipe_patches(name)]
            self.assertIn('0001-radv-amdgpu-pad-page-cpu-page-size.patch', names, name)
            for path in check.recipe_patches(name):
                self.assertTrue(path.is_file(), path)

    def test_host_and_guest_carry_the_same_patches(self):
        host = {p.name: p.read_bytes() for p in check.recipe_patches('mesa-aurora')}
        guest = {p.name: p.read_bytes() for p in check.recipe_patches('mesa-aurora-fex-guest')}
        self.assertEqual(host, guest)

    def test_recipes_share_one_mesa_pin(self):
        pins = json.loads((ROOT / 'sources.json').read_text())
        self.assertEqual(pins['mesa-aurora'], pins['mesa-aurora-fex-guest'])


if __name__ == '__main__':
    unittest.main()
