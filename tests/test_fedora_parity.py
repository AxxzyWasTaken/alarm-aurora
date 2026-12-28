"""Guard source lockstep and exercise lifecycle behavior without a device."""
import configparser
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GL = ROOT / 'packages/aurora-flatpak-gl'


class ParityTests(unittest.TestCase):
    def test_archive_recipes_match_their_source_record(self):
        sources = json.loads((ROOT / 'sources.json').read_text())
        for key, recipe in (('kernel-aurora', 'linux-aurora'),
                            ('aurora-audio', 'aurora-audio'),
                            ('alsa-utils', 'alsa-utils-aurora')):
            text = (ROOT / 'packages' / recipe / 'PKGBUILD').read_text()
            with self.subTest(package=recipe):
                self.assertEqual(re.search(r'^_commit=(.*)$', text, re.M)[1], sources[key]['commit'])
                self.assertIn(sources[key].get('payload_sha256', sources[key]['sha256']), text)

    def test_mesa_consumers_pin_the_host_version_commit_and_archive(self):
        sources = json.loads((ROOT / 'sources.json').read_text())
        self.assertEqual(sources['mesa-aurora'], sources['mesa-aurora-fex-guest'])
        recipes = [(ROOT / 'packages' / name / 'PKGBUILD').read_text()
                   for name in ('mesa-aurora', 'mesa-aurora-fex-guest', 'aurora-flatpak-gl',
                                'aurora-flatpak-gl-x86_64')]
        for field in ('epoch', 'pkgver', 'pkgrel', '_commit'):
            values = [re.search(rf'^{field}=(.*)$', text, re.M)[1] for text in recipes]
            self.assertEqual(len(set(values)), 1, (field, values))
        for text in recipes[1:]:
            self.assertIn('_sha256=' + sources['mesa-aurora']['sha256'], text)

    def test_local_source_checksums_are_current(self):
        # Parse through bash so source array ordering and variable expansion match makepkg.
        names = ('alsa-utils-aurora', 'aurora-audio', 'aurora-system-fixes',
                 'aurora-flatpak-gl', 'aurora-flatpak-gl-x86_64', 'mesa-aurora-fex-guest', 'linux-aurora')
        for name in names:
            directory = ROOT / 'packages' / name
            result = subprocess.check_output(['bash', '-c',
                'source "$1"; for i in "${!source[@]}"; do printf "%s %s\\n" "${source[$i]}" "${sha256sums[$i]}"; done',
                'sources', str(directory / 'PKGBUILD')], text=True)
            for line in result.splitlines():
                source, digest = line.split()
                if '://' not in source:
                    with self.subTest(package=name, source=source):
                        self.assertEqual(hashlib.sha256((directory / source).read_bytes()).hexdigest(), digest)

    def test_mutter_leaves_the_render_only_gpu_card_alone(self):
        # Match both drm/asahi platform drivers and drm/aurora (drm_aurora).
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        rules = [l for l in (directory / '62-aurora-gpu-render-only.rules').read_text().splitlines()
                 if l and not l.startswith('#')]
        self.assertEqual(rules, ['SUBSYSTEM=="drm", KERNEL=="card[0-9]*", '
                                 'DRIVERS=="aurora|aurora-g15|aurora-g16|aurora-g18|drm_aurora", '
                                 'TAG+="mutter-device-ignore"'])
        pkgbuild = (directory / 'PKGBUILD').read_text()
        self.assertIn('"$pkgdir/usr/lib/udev/rules.d/62-aurora-gpu-render-only.rules"', pkgbuild)

    def test_host_clicks_only_where_an_actuator_is(self):
        # Same rule as Fedora's aurora-platform: macOS plays every click from
        # the host; only MTP trackpads with an actuator node switch.
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        rules = [l for l in (directory / '64-aurora-trackpad-clicks.rules').read_text().splitlines()
                 if l and not l.startswith('#')]
        self.assertEqual(rules, ['ACTION=="add|bind", SUBSYSTEM=="hid", DRIVER=="magicmouse", '
                                 'ENV{HID_NAME}=="Apple MTP multi-touch", TEST=="../of_node/actuator", '
                                 'ATTR{[module/hid_magicmouse]parameters/haptic_press}="Y"'])
        pkgbuild = (directory / 'PKGBUILD').read_text()
        self.assertIn('"$pkgdir/usr/lib/udev/rules.d/64-aurora-trackpad-clicks.rules"', pkgbuild)

    def test_trackpad_packages_leave_palm_policy_to_libinput(self):
        packages = ROOT / 'packages'
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / 'pkg'
            subprocess.run(['bash', '-ec', 'source PKGBUILD; pkgdir=$1; package',
                            'bash', str(stage)], cwd=packages / 'aurora-system-fixes', check=True)
            self.assertTrue((stage / 'usr/lib/udev/rules.d/64-aurora-trackpad-clicks.rules').is_file())
            # Simulate the pinned Neo source release without fetching it.
            recipe = packages / 'aurora-neo-platform-config' / 'PKGBUILD'
            subprocess.run(['bash', '-ec', """
                source "$1"
                pkgdir=$2
                mkdir "$pkgname-$_commit"
                touch "$pkgname-$_commit/LICENSE"
                cat > "$pkgname-$_commit/Makefile" <<'EOF'
install:
\tinstall -Dm644 LICENSE $(DESTDIR)/usr/share/libinput/60-aurora-neo-j700.quirks
\tinstall -Dm644 LICENSE $(DESTDIR)/usr/lib/NetworkManager/conf.d/80-aurora-neo-mt7932.conf
EOF
                package
            """, 'bash', str(recipe), str(stage)], cwd=tmp, check=True)
            self.assertTrue((stage / 'usr/lib/NetworkManager/conf.d/80-aurora-neo-mt7932.conf').is_file())
            self.assertEqual(list((stage / 'usr/share/libinput').glob('*.quirks')), [])

    def test_mission_control_key_opens_the_overview(self):
        # Same default as Fedora's aurora-platform-core: F3 (KEY_SCALE,
        # XF86LaunchA) shows every open window, as Mission Control does.
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        override = configparser.ConfigParser(interpolation=None)
        override.optionxform = str
        override.read_string((directory / '60_aurora-apple-keys.gschema.override').read_text())
        self.assertEqual(override.sections(), ['org.gnome.shell.keybindings'])
        self.assertEqual(dict(override['org.gnome.shell.keybindings']),
                         {'toggle-overview': "['XF86LaunchA']"})
        pkgbuild = (directory / 'PKGBUILD').read_text()
        self.assertIn('"$pkgdir/usr/share/glib-2.0/schemas/60_aurora-apple-keys.gschema.override"',
                      pkgbuild)

    def test_brcmfmac_wifi_powersave_dropin(self):
        # Scoped to driver:brcmfmac via a named [connection-*] section so it
        # enables 802.11 power save on Apple Broadcom radios without affecting
        # other drivers and takes precedence over generic [connection] defaults.
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        conf = configparser.ConfigParser(interpolation=None)
        conf.optionxform = str
        conf.read_string((directory / '85-aurora-brcmfmac-powersave.conf').read_text())
        self.assertEqual(conf.sections(), ['connection-aurora-brcmfmac-powersave'])
        self.assertEqual(dict(conf['connection-aurora-brcmfmac-powersave']), {
            'match-device': 'driver:brcmfmac',
            'wifi.powersave': '3',
        })
        pkgbuild = (directory / 'PKGBUILD').read_text()
        self.assertIn('"$pkgdir/usr/lib/NetworkManager/conf.d/85-aurora-brcmfmac-powersave.conf"',
                      pkgbuild)

    def test_power_defaults_apply_on_every_apple_silicon_mac(self):
        # Neither setting depends on the SoC: one unit, wanted by sysinit.target
        # from the package, skipped by ConditionFirmware off Apple silicon.
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        text = (directory / 'aurora-power-defaults.service').read_text()
        unit = configparser.ConfigParser(interpolation=None, strict=False)
        unit.optionxform = str
        unit.read_string(text)
        self.assertEqual(unit['Unit']['ConditionFirmware'], 'device-tree-compatible(apple,arm-platform)')
        self.assertEqual(unit['Service']['Type'], 'oneshot')
        self.assertNotIn('Install', unit)
        # Same order as the Fedora and NixOS ports: aurora-power-modes takes its
        # Balanced baseline from the values it finds at start.
        self.assertEqual(unit['Unit']['Before'].split(),
                         ['sysinit.target', 'aurora-power-modes.service', 'shutdown.target'])
        self.assertEqual([l for l in text.splitlines() if l.startswith('ExecStart=')], [
            "ExecStart=-/usr/bin/sh -c 'echo powersupersave > /sys/module/pcie_aspm/parameters/policy'",
            'ExecStart=/usr/bin/sysctl -q -w kernel.sched_util_clamp_min_rt_default=0'])
        recipe = (directory / 'PKGBUILD').read_text()
        self.assertIn('install -Dm644 aurora-power-defaults.service '
                      '"$pkgdir/usr/lib/systemd/system/aurora-power-defaults.service"', recipe)
        self.assertIn('ln -s ../aurora-power-defaults.service '
                      '"$pkgdir/usr/lib/systemd/system/sysinit.target.wants/aurora-power-defaults.service"', recipe)

    def test_reboot_watchdog_fits_the_apple_hardware_watchdog(self):
        # Same drop-in as Fedora's aurora-platform: the Apple SoC watchdog
        # (24 MHz, 32-bit) cannot time out later than about 178 s.
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        conf = (directory / '90-aurora-reboot-watchdog.conf').read_text()
        values = dict(re.findall(r'(?m)^(\w+WatchdogSec)=(\S+)$', conf))
        self.assertEqual(values, {'RebootWatchdogSec': '2min', 'KExecWatchdogSec': '2min'})
        self.assertIn('[Manager]', conf.splitlines())
        for value in values.values():
            self.assertLessEqual(int(value[:-3]) * 60, (2**32 - 1) // 24_000_000)
        recipe = (directory / 'PKGBUILD').read_text()
        self.assertIn('install -Dm644 90-aurora-reboot-watchdog.conf '
                      '"$pkgdir/usr/lib/systemd/system.conf.d/90-aurora-reboot-watchdog.conf"', recipe)

    def test_mount_ratelimit_burst_avoids_early_boot_stall(self):
        # Match Fedora's aurora-platform drop-in: raise systemd's 5/s
        # mount-monitor-dispatch burst to 50 so early boot mounts do not stall.
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        conf = (directory / '90-aurora-mount-ratelimit.conf').read_text()
        self.assertIn('[Manager]', conf.splitlines())
        self.assertIn('ManagerEnvironment=SYSTEMD_DEFAULT_MOUNT_RATE_LIMIT_BURST=50', conf.splitlines())
        recipe = (directory / 'PKGBUILD').read_text()
        self.assertIn('install -Dm644 90-aurora-mount-ratelimit.conf '
                      '"$pkgdir/usr/lib/systemd/system.conf.d/90-aurora-mount-ratelimit.conf"', recipe)

    def test_shutdown_timeouts_bounded(self):
        # Bound system and user manager stop/abort timeouts for fast clean shutdowns.
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        sys_conf = (directory / '90-aurora-shutdown-timeouts.conf').read_text()
        user_conf = (directory / '90-aurora-user-shutdown-timeouts.conf').read_text()
        self.assertIn('[Manager]', sys_conf.splitlines())
        self.assertIn('[Manager]', user_conf.splitlines())
        self.assertEqual(dict(re.findall(r'(?m)^(Default\w+Sec)=(\S+)$', sys_conf)), {
            'DefaultTimeoutStopSec': '15s',
            'DefaultTimeoutAbortSec': '10s',
        })
        self.assertEqual(dict(re.findall(r'(?m)^(Default\w+Sec)=(\S+)$', user_conf)), {
            'DefaultTimeoutStopSec': '10s',
            'DefaultTimeoutAbortSec': '5s',
        })
        recipe = (directory / 'PKGBUILD').read_text()
        self.assertIn('install -Dm644 90-aurora-shutdown-timeouts.conf '
                      '"$pkgdir/usr/lib/systemd/system.conf.d/90-aurora-shutdown-timeouts.conf"', recipe)
        self.assertIn('install -Dm644 90-aurora-user-shutdown-timeouts.conf '
                      '"$pkgdir/usr/lib/systemd/user.conf.d/90-aurora-shutdown-timeouts.conf"', recipe)

    def test_zram_swap_as_on_fedora(self):
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        conf = (directory / 'zram-generator.conf').read_text()
        self.assertEqual([line for line in conf.splitlines() if line and not line.startswith('#')],
                         ['[zram0]', 'zram-size = min(ram, 8192)'])
        recipe = (directory / 'PKGBUILD').read_text()
        self.assertRegex(recipe, r"(?m)^depends=\([^)]*'zram-generator'")
        # Not a zram-generator.conf.d drop-in: that would override the user's
        # /etc/systemd/zram-generator.conf.
        self.assertIn('install -Dm644 zram-generator.conf "$pkgdir/usr/lib/systemd/zram-generator.conf"', recipe)
        self.assertNotIn('$pkgdir/usr/lib/systemd/zram-generator.conf.d', recipe)

    def test_oomd_protects_compositor_from_app_slice_memory_hogs(self):
        # Match Fedora's oomd thresholds (80%/20s) without MemoryHigh=, protect
        # session.slice via MemoryMin/MemoryLow, enable systemd-oomd, and sort
        # ahead of Omarchy's 10-oomd.conf and /etc/systemd/oomd.conf.d/10-omarchy.conf.
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        conf = (directory / '10-aurora-oomd.conf').read_text()
        self.assertIn('[Slice]', conf.splitlines())
        self.assertNotRegex(conf, r'(?m)^\s*MemoryHigh=')
        self.assertNotRegex(conf, r'(?m)^\s*ManagedOOMMemoryPressureLimit=')
        self.assertIn('ManagedOOMMemoryPressure=kill', conf.splitlines())
        self.assertIn('ManagedOOMSwap=kill', conf.splitlines())
        self.assertLess('10-aurora-oomd.conf', '10-oomd.conf')
        defaults = (directory / '10-aurora-oomd-defaults.conf').read_text()
        self.assertIn('[OOM]', defaults.splitlines())
        self.assertIn('DefaultMemoryPressureLimit=80%', defaults.splitlines())
        self.assertIn('DefaultMemoryPressureDurationSec=20s', defaults.splitlines())
        self.assertLess('10-aurora-oomd-defaults.conf', '10-omarchy.conf')
        user_protect = (directory / '10-aurora-user-slice-protect.conf').read_text()
        self.assertIn('[Slice]', user_protect.splitlines())
        self.assertIn('MemoryMin=256M', user_protect.splitlines())
        self.assertIn('MemoryLow=512M', user_protect.splitlines())
        svc_protect = (directory / '10-aurora-session-protect-user-service.conf').read_text()
        self.assertIn('[Service]', svc_protect.splitlines())
        self.assertIn('MemoryMin=256M', svc_protect.splitlines())
        self.assertIn('MemoryLow=512M', svc_protect.splitlines())
        sess_protect = (directory / '10-aurora-session-protect.conf').read_text()
        self.assertIn('[Slice]', sess_protect.splitlines())
        self.assertIn('MemoryMin=256M', sess_protect.splitlines())
        self.assertIn('MemoryLow=512M', sess_protect.splitlines())
        self.assertIn('ManagedOOMMemoryPressure=auto', sess_protect.splitlines())
        self.assertIn('ManagedOOMSwap=auto', sess_protect.splitlines())
        # These sort before Omarchy's 10-omarchy*.conf too, so its values win.
        self.assertLess('10-aurora-session-protect.conf', '10-omarchy-memory.conf')
        recipe = (directory / 'PKGBUILD').read_text()
        for src, dst in (
            ('10-aurora-oomd.conf', '"$pkgdir/usr/lib/systemd/user/app.slice.d/10-aurora-oomd.conf"'),
            ('10-aurora-oomd-defaults.conf', '"$pkgdir/usr/lib/systemd/oomd.conf.d/10-aurora-oomd-defaults.conf"'),
            ('10-aurora-user-slice-protect.conf', '"$pkgdir/usr/lib/systemd/system/user.slice.d/10-aurora-session-protect.conf"'),
            ('10-aurora-user-slice-protect.conf', '"$pkgdir/usr/lib/systemd/system/user-.slice.d/10-aurora-session-protect.conf"'),
            ('10-aurora-session-protect-user-service.conf', '"$pkgdir/usr/lib/systemd/system/user@.service.d/10-aurora-session-protect.conf"'),
            ('10-aurora-session-protect.conf', '"$pkgdir/usr/lib/systemd/user/session.slice.d/10-aurora-session-protect.conf"'),
        ):
            self.assertIn(f'install -Dm644 {src} {dst}', recipe)
        self.assertIn('multi-user.target.wants/systemd-oomd.service', recipe)
        self.assertIn('sockets.target.wants/systemd-oomd.socket', recipe)

    def test_mthp_2m_tmpfiles_dropin(self):
        # 16 KiB Apple Silicon kernels: demote 32 MiB PMD THP to madvise,
        # enable 2 MiB contpte mTHP unconditionally, and cap khugepaged
        # empty-PTE collapse at 256 without touching global THP or 64 KiB mTHP.
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        lines = [l for l in (directory / '99-aurora-mthp-2m.conf').read_text().splitlines()
                 if l and not l.startswith('#')]
        self.assertEqual(lines, [
            'w- /sys/kernel/mm/transparent_hugepage/hugepages-32768kB/enabled - - - - madvise',
            'w- /sys/kernel/mm/transparent_hugepage/hugepages-2048kB/enabled - - - - always',
            'w- /sys/kernel/mm/transparent_hugepage/khugepaged/max_ptes_none - - - - 256',
        ])
        recipe = (directory / 'PKGBUILD').read_text()
        self.assertIn('install -Dm644 99-aurora-mthp-2m.conf '
                      '"$pkgdir/usr/lib/tmpfiles.d/99-aurora-mthp-2m.conf"', recipe)

    def test_flatpak_install_upgrade_remove_preserves_admin_settings(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repo, overrides, log = root / 'repo', root / 'global', root / 'calls'
            (repo / 'objects').mkdir(parents=True)
            refs = repo / 'refs/heads/runtime/org.freedesktop.Platform.GL.aurora/aarch64'
            refs.mkdir(parents=True)
            for branch in ('25.08', '26.08'):
                (refs / branch).touch()
                icd_dir = root / 'deploy' / branch / 'files/vulkan/icd.d'
                icd_dir.mkdir(parents=True)
                (icd_dir / 'asahi_icd.aarch64.json').write_text(
                    '{"file_format_version":"1.0.0","ICD":{"library_path":"libvulkan_asahi.so"}}\n')
            overrides.write_text('[Environment]\nVK_DRIVER_FILES=/admin/custom.json\nOTHER=keep\n')
            helper = GL / 'aurora-flatpak-gl'
            flatpak = root / 'flatpak'
            flatpak.write_text('''#!/bin/bash
printf '%s\n' "$*" >> "$TEST_LOG"
case $1 in
  remotes) echo aurora-gl ;;
  list) printf '%s\n' org.freedesktop.Platform.GL.aurora/aarch64/25.08 org.freedesktop.Platform.GL.aurora/aarch64/26.08 ;;
  info) printf '%s/deploy/%s\n' "$TEST_ROOT" "${4##*/}" ;;
  override) printf '%s\n' "${3#--env=}" >> "$TEST_OVERRIDES" ;;
esac
''')
            flatpak.chmod(0o755)
            env = {**os.environ, 'PATH': str(root) + ':' + os.environ['PATH'],
                   'TEST_LOG': str(log), 'TEST_OVERRIDES': str(overrides), 'TEST_ROOT': str(root),
                   'AURORA_FLATPAK_GL_REPO': str(repo), 'AURORA_FLATPAK_GL_OVERRIDES': str(overrides)}
            for action in ('enable', 'enable', 'disable'):
                subprocess.run(['bash', str(helper), action], env=env, check=True)
            calls = log.read_text()
            for branch in ('25.08', '26.08'):
                self.assertIn('install --system --noninteractive -y --or-update aurora-gl runtime/'
                              'org.freedesktop.Platform.GL.aurora/aarch64/' + branch, calls)
            self.assertNotIn('--env=VK_DRIVER_FILES=', calls)
            self.assertEqual(overrides.read_text(),
                             '[Environment]\nVK_DRIVER_FILES=/admin/custom.json\nOTHER=keep\n')

    def test_ordered_kernel_requirements_still_reject_dropped_shared_hardware(self):
        spec = importlib.util.spec_from_file_location('config', ROOT / 'packages/linux-aurora/validate-config.py')
        validator = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(validator)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            shared, policy, resolved = (root / name for name in ('shared', 'policy', 'resolved'))
            shared.write_text('CONFIG_SPI_HID_APPLE_OF=m\nCONFIG_APPLE_SEP=m\n')
            policy.write_text('CONFIG_SPI_HID_APPLE_OF=y\n')
            resolved.write_text('CONFIG_SPI_HID_APPLE_OF=y\nCONFIG_APPLE_SEP=m\n')
            validator.validate(shared, resolved, policy)
            resolved.write_text('CONFIG_SPI_HID_APPLE_OF=y\n# CONFIG_APPLE_SEP is not set\n')
            with self.assertRaisesRegex(ValueError, 'CONFIG_APPLE_SEP'):
                validator.validate(shared, resolved, policy)

    def test_mesa_aurora_ships_vulkan_device_select_layer(self):
        text = (ROOT / 'packages/mesa-aurora/PKGBUILD').read_text()
        self.assertIn('-Dvulkan-layers=device-select', text)
        self.assertIn('_tools_options=("${_tools_options[@]/#-Dvulkan-layers=*/-Dvulkan-layers=}")', text)
        self.assertIn('libVkLayer_MESA_device_select.so', text)
        self.assertIn('VkLayer_MESA_device_select.json', text)
        mesa_pkg = text.split('package_mesa-aurora() {', 1)[1].split('\n}\n', 1)[0]
        self.assertIn('vulkan-mesa-implicit-layers=$epoch:$pkgver', mesa_pkg)
        self.assertIn("'vulkan-mesa-implicit-layers'", mesa_pkg)


    def test_usb_block_devices_cap_dirty_writeback_ratio(self):
        directory = ROOT / 'packages' / 'aurora-system-fixes'
        text = (directory / '65-aurora-usb-bdi-strict-limit.rules').read_text()
        self.assertIn('SUBSYSTEM=="block"', text)
        self.assertIn('ENV{DEVTYPE}=="disk"', text)
        self.assertIn('SUBSYSTEMS=="usb"', text)
        self.assertIn('ATTR{bdi/max_ratio}="40"', text)
        self.assertIn('ATTR{bdi/strict_limit}="1"', text)
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / 'pkg'
            subprocess.run(['bash', '-ec', 'source PKGBUILD; pkgdir=$1; package',
                            'bash', str(stage)], cwd=directory, check=True)
            self.assertTrue((stage / 'usr/lib/udev/rules.d/65-aurora-usb-bdi-strict-limit.rules').is_file())


if __name__ == '__main__':
    unittest.main()
