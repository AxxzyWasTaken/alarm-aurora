"""Run the updater's makepkg check() suites in repository checks too.

test_bootchain.py is fedora-aurora's suite for the shared bootchain.py;
test_bootchain_arch.py covers the Arch layout and its trial transactions.
Both need dtc: makepkg's check() and stage2.yml have it. Without it (the
packages.yml metadata job) the suites are reported as skipped, not run.
"""
import importlib.util
from pathlib import Path
import shutil
import sys
import unittest

sys.dont_write_bytecode = True
PACKAGE = Path(__file__).resolve().parents[1] / 'packages/update-aura'
modules = []
for name in ('test_bootchain', 'test_bootchain_arch'):
    spec = importlib.util.spec_from_file_location(f'update_aura_{name}', PACKAGE / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    modules.append(module)


@unittest.skip('requires dtc')
class WithoutDtc(unittest.TestCase):
    def test_bootchain_suites(self):
        pass


def load_tests(loader, tests, pattern):
    if not (shutil.which('dtc') and shutil.which('fdtget')):
        return loader.loadTestsFromTestCase(WithoutDtc)
    suite = unittest.TestSuite()
    for module in modules:
        suite.addTests(loader.loadTestsFromModule(module))
    return suite
