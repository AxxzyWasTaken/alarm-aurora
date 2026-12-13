import configparser
import re
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / 'packages/aurora-m5-platform-config'
UNIT = PKG / 'aurora-m5-sleep-policy.service'


def ini(path):
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.optionxform = str
    parser.read_string(path.read_text())
    return parser


def exec_start():
    lines = [l for l in UNIT.read_text().splitlines() if l.startswith('ExecStart=')]
    assert len(lines) == 1, lines
    return lines[0][len('ExecStart='):]


class M5PlatformConfigTests(unittest.TestCase):
    def test_policy_unit_runs_on_every_mac_before_logind(self):
        unit = ini(UNIT)
        self.assertNotIn('ConditionFirmware', unit['Unit'])
        self.assertEqual(unit['Service']['Type'], 'oneshot')
        self.assertEqual(unit['Service']['RemainAfterExit'], 'yes')
        self.assertIn('systemd-logind.service', unit['Unit']['Before'].split())
        self.assertNotIn('Install', unit)
        pkgbuild = (PKG / 'PKGBUILD').read_text()
        self.assertIn('ln -s ../aurora-m5-sleep-policy.service '
                      '"$pkgdir/usr/lib/systemd/system/sysinit.target.wants/aurora-m5-sleep-policy.service"', pkgbuild)

    def test_the_lid_suspends_and_the_sleep_mode_is_left_to_the_kernel(self):
        lid = ini(PKG / '01-aurora-m5-lid.conf')['Login']
        self.assertEqual(dict(lid), {'HandleLidSwitch': 'suspend', 'HandleLidSwitchExternalPower': 'suspend',
                                     'HandleLidSwitchDocked': 'suspend'})
        for gone in ('50-aurora-m5-rtc-safety', '90-aurora-m5-deep.conf', 'aurora-m5-sleep.conf'):
            self.assertFalse((PKG / gone).exists(), gone)
        self.assertNotIn('backup=', (PKG / 'PKGBUILD').read_text())

    def test_policy_only_when_the_kernel_selected_deep(self):
        argv = shlex.split(exec_start())
        self.assertEqual(argv[:2], ['/usr/bin/sh', '-ec'])
        for mem_sleep, installed in (('s2idle [deep]\n', True), ('[s2idle] deep\n', False),
                                     ('[s2idle]\n', False), (None, False)):
            with self.subTest(mem_sleep=mem_sleep), tempfile.TemporaryDirectory() as tmp:
                tmp = Path(tmp)
                share = tmp / 'share'
                share.mkdir()
                (share / '01-aurora-m5-lid.conf').write_text((PKG / '01-aurora-m5-lid.conf').read_text())
                if mem_sleep is not None:
                    (tmp / 'mem_sleep').write_text(mem_sleep)
                # A policy left by 1-2 under its old, later-sorting name must go.
                legacy = tmp / 'run/logind.conf.d/90-aurora-m5-lid.conf'
                legacy.parent.mkdir(parents=True)
                legacy.write_text('[Login]\nHandleLidSwitch=suspend\n')
                script = (argv[2].replace('/sys/power/mem_sleep', str(tmp / 'mem_sleep'))
                          .replace('/usr/share/aurora-m5-platform-config', str(share))
                          .replace('/run/systemd', str(tmp / 'run')))
                result = subprocess.run(['sh', '-ec', script], capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                dropin = tmp / 'run/logind.conf.d/01-aurora-m5-lid.conf'
                self.assertEqual(dropin.exists(), installed)
                self.assertFalse(legacy.exists())

    def test_any_other_lid_setting_wins(self):
        # logind merges drop-ins in file-name order across /etc, /run and /usr/lib and the
        # last setting wins, so the policy must sort before every other drop-in: a lid
        # choice from the administrator or another package then overrides it.
        name = '01-aurora-m5-lid.conf'
        self.assertIn('/run/systemd/logind.conf.d/' + name, exec_start())
        shipped = {m for f in ROOT.glob('packages/*/PKGBUILD')
                   for m in re.findall(r'logind\.conf\.d/([A-Za-z0-9._-]+\.conf)', f.read_text())}
        shipped.discard(name)
        self.assertTrue(shipped)
        for other in sorted(shipped) + ['10-ignore-power-button.conf', '30-lid-external-power.conf']:
            with self.subTest(other=other):
                self.assertLess(name, other)

    def test_an_upgrade_reruns_the_unit(self):
        install = (PKG / 'aurora-m5-platform-config.install').read_text()
        self.assertIn('post_upgrade()', install)
        self.assertIn('systemctl restart aurora-m5-sleep-policy.service', install)
        # The scriptlet runs before systemd reloads units, so it removes the
        # earlier release's policy itself.
        upgrade = install[install.index('post_upgrade()'):]
        self.assertIn('rm -f /run/systemd/logind.conf.d/90-aurora-m5-lid.conf', upgrade)
        # The restart must run this release's unit, not the one systemd still has loaded.
        self.assertLess(upgrade.index('systemctl daemon-reload'),
                        upgrade.index('systemctl restart aurora-m5-sleep-policy.service'))

    def test_aurora_boot_pulls_it_in(self):
        self.assertIn("'aurora-m5-platform-config'", (ROOT / 'packages/aurora-boot/PKGBUILD').read_text())


if __name__ == '__main__':
    unittest.main()
