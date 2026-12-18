# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the pacman scriptlets without a running service, sysfs or ESP."""
import pathlib
import subprocess
import tempfile
import unittest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / 'packages/aurora-sep/aurora-sep.install'


class Install(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.systemd = self.root / 'systemd'
        self.diag = self.root / 'devices/fake.sep/diag/os_identity'
        self.script = SCRIPT.read_text().replace('/run/systemd/system', str(self.systemd))
        self.script = self.script.replace('/sys/bus/platform/devices/', str(self.root / 'devices') + '/')

    def check_calls(self, expected, fail=''):
        stub = 'systemctl() { echo "$*"; [ "$1" != "$FAIL" ]; }\n'
        for action in ('post_install', 'post_upgrade'):
            with self.subTest(action=action, fail=fail):
                proc = subprocess.run(['bash', '-c', stub + self.script + '\n' + action],
                                      env={'FAIL': fail}, capture_output=True, text=True)
                self.assertEqual(proc.returncode, int(bool(fail)), proc.stderr)
                self.assertEqual(proc.stdout.splitlines(), expected)

    def test_offline_and_no_driver(self):
        self.check_calls([])
        self.systemd.mkdir()
        self.check_calls([])
        self.systemd.rmdir()
        self.diag.parent.mkdir(parents=True)
        self.diag.touch()
        self.check_calls([])

    def test_reload_before_start_without_existing_mirror(self):
        self.systemd.mkdir()
        self.diag.parent.mkdir(parents=True)
        self.diag.touch()
        expected = ['daemon-reload', 'start aurora-sep-identity-mirror.service']
        self.check_calls(expected)
        self.check_calls(['daemon-reload'], 'daemon-reload')
        self.check_calls(expected, 'start')
