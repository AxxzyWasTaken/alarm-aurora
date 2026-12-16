import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packages/aurora-firmware'
MT7932_FIRMWARE = (
    'mediatek/mt7932/IZUBA_WIFI_MT7932_patch_mcu_1_2_hdr.bin', 'mediatek/mt7932/IZUBA_W7932_2.bin',
    'mediatek/mt7932/ppr.bin', 'mediatek/mt7932/oca2.bin', 'mediatek/mt7932/wcal.bin',
    'mediatek/mt7932/config-original.bin', 'mediatek/MT7932B0_OS_TypeB_0.1.44.0_241001003711.bin',
    'mediatek/MT7932B1_OS_TypeB_0.1.133.0_260128190103.bin',
    'mediatek/MT7932_PTB_IzubaA_0.1.0.0_20251021141303.ptx', 'mediatek/j700-mt7932-btcal.bin',
    'mediatek/j700-mt7932-bdaddr.bin', 'mediatek/mt7932/policy/world-XZ.bin',
)


NEO = 'apple,j700\0apple,t8140\0'
M2 = 'apple,j413\0apple,t8112\0'


def device_tree(root, compatible, radio='pci14e4,4433', als_calibration=None, trackpad=True,
                trackpad_firmware=None):
    """A device tree in the shape of the live one: the parts the admission reads."""
    dt = root / 'dt'
    dt.mkdir(parents=True, exist_ok=True)

    def node(path, compatible, **properties):
        directory = dt / path
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'compatible').write_bytes(compatible.encode())
        for name, value in properties.items():
            (directory / name.replace('_', '-')).write_bytes(value.encode())
        return directory

    (dt / 'compatible').write_bytes(compatible.encode())
    soc = compatible.split('\0')[1].removeprefix('apple,')
    node('soc', 'simple-bus\0')
    wifi = '/soc/pcie@1cb0000000/pci@0,0/wifi@0,0'
    node(wifi.lstrip('/'), radio + '\0')
    (dt / 'aliases').mkdir(exist_ok=True)
    (dt / 'aliases/wifi0').write_bytes(wifi.encode() + b'\0')
    node('soc/aop@310c00000', f'apple,{soc}-aop\0')
    als = {} if als_calibration is None else {'firmware_name': als_calibration + '\0'}
    node('soc/aop@310c00000/als', f'apple,{soc}-aop-als\0apple,aop-als\0', **als)
    if trackpad:
        hid = node('soc/fifo@314b14000/input@8000', 'apple,dockchannel-hid\0')
        (hid / 'multi-touch').mkdir()
        if trackpad_firmware is not None:
            (hid / 'multi-touch/firmware-name').write_bytes(trackpad_firmware.encode() + b'\0')
    return dt


class PeripheralAdmissionTests(unittest.TestCase):
    def admit(self, root, compatible, bluetooth=False, **tree):
        dt = root / 'dt'
        if not dt.exists():
            device_tree(root, compatible, **tree)
        modprobe = root / 'modprobe'
        modprobe.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$AURORA_TEST_CALLS"\n')
        modprobe.chmod(0o755)
        calls = root / 'module-calls'
        calls.unlink(missing_ok=True)
        env = dict(
            os.environ,
            AURORA_DT_ROOT=str(dt),
            AURORA_FIRMWARE_ROOT=str(root / 'firmware'),
            AURORA_MODPROBE=str(modprobe),
            AURORA_SYS_MODULE=str(root / 'sys-module'),
            AURORA_TEST_CALLS=str(calls),
            AURORA_ADMIT_BLUETOOTH='1' if bluetooth else '0',
        )
        script = PACKAGE / 'aurora-peripheral-firmware.sh'
        result = subprocess.run(['sh', str(script)], check=True, env=env, capture_output=True)
        return calls.read_text().splitlines(), result.stderr

    @staticmethod
    def firmware(root, *names):
        for name in names:
            path = root / 'firmware' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture')

    def neo(self, root):
        device_tree(root, NEO, radio='pci14c3,7932', als_calibration='apple/j700-aop-als-cal.bin',
                    trackpad_firmware='apple/tpmtfw-j700.bin')

    def test_neo_keyboard_probe_follows_firmware_admission(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.neo(root)
            self.firmware(root, 'apple/tpmtfw-j700.bin')
            calls, stderr = self.admit(root, NEO)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid'])
            self.assertNotIn(b'trackpad firmware', stderr)
            self.assertIn(b'ALS calibration apple/j700-aop-als-cal.bin missing', stderr)

            (root / 'firmware/apple/tpmtfw-j700.bin').unlink()
            calls, stderr = self.admit(root, NEO)
            self.assertIn(b'trackpad firmware apple/tpmtfw-j700.bin missing', stderr)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid'])

    def test_neo_admits_aop_and_radio_once_their_firmware_is_in_place(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.neo(root)
            self.firmware(root, 'apple/tpmtfw-j700.bin', 'apple/j700-aop-als-cal.bin', *MT7932_FIRMWARE)
            calls, stderr = self.admit(root, NEO)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop', 'mt7932-fullmac'], stderr)
            calls, stderr = self.admit(root, NEO, bluetooth=True)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop', 'mt7932-fullmac', 'mt7932_bt_pcie'], stderr)

            (root / 'firmware' / MT7932_FIRMWARE[0]).unlink()
            calls, stderr = self.admit(root, NEO)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertIn(b'required firmware is missing: ' + MT7932_FIRMWARE[0].encode(), stderr)

    def test_neo_admits_27_2_and_stable_bt_firmware_names(self):
        base = [
            f for f in MT7932_FIRMWARE
            if not f.startswith(('mediatek/MT7932B0_', 'mediatek/MT7932B1_', 'mediatek/MT7932_PTB_'))
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.neo(root)
            self.firmware(
                root, 'apple/tpmtfw-j700.bin', 'apple/j700-aop-als-cal.bin', *base,
                'mediatek/MT7932B0_OS_TypeB_0.1.44.0_241001003711.bin',
                'mediatek/MT7932B1_OS_TypeB_2.0.177.0_260706180356.bin',
                'mediatek/MT7932_PTB_IzubaA_0.1.0.0_20251021141303.ptx',
            )
            calls, stderr = self.admit(root, NEO, bluetooth=True)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop', 'mt7932-fullmac', 'mt7932_bt_pcie'], stderr)

            (root / 'firmware/mediatek/MT7932B1_OS_TypeB_2.0.177.0_260706180356.bin').unlink()
            calls, stderr = self.admit(root, NEO, bluetooth=True)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertIn(b'required firmware is missing: mediatek/mt7932/bt-b1.bin', stderr)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.neo(root)
            self.firmware(
                root, 'apple/tpmtfw-j700.bin', 'apple/j700-aop-als-cal.bin', *base,
                'mediatek/mt7932/bt-b0.bin', 'mediatek/mt7932/bt-b1.bin', 'mediatek/mt7932/bt-ptb.ptx',
            )
            calls, stderr = self.admit(root, NEO, bluetooth=True)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop', 'mt7932-fullmac', 'mt7932_bt_pcie'], stderr)

    def test_selection_follows_the_device_tree_not_the_board(self):
        # The same board name with a Broadcom radio and an ALS that names no
        # calibration file: aop loads and the MT7932 drivers stay out.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls, stderr = self.admit(root, NEO)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'], stderr)
        # An MT7932 behind wifi0 on another board is admitted as on the Neo.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.firmware(root, 'apple/tpmtfw-j413.bin', *MT7932_FIRMWARE)
            calls, stderr = self.admit(root, M2, radio='pci14c3,7932', trackpad_firmware='apple/tpmtfw-j413.bin')
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop', 'mt7932-fullmac'], stderr)

    def test_other_macs_keep_their_keyboard_driver(self):
        # M2 and later MacBooks use the same driver; desktops only load it.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.firmware(root, 'apple/tpmtfw-j413.bin')
            calls, stderr = self.admit(root, M2, trackpad_firmware='apple/tpmtfw-j413.bin')
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertNotIn(b'trackpad firmware', stderr)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls, stderr = self.admit(root, M2, trackpad_firmware='apple/tpmtfw-j413.bin')
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertIn(b'trackpad firmware apple/tpmtfw-j413.bin missing', stderr)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls, stderr = self.admit(root, 'apple,j274\0apple,t8103\0', trackpad=False)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertNotIn(b'trackpad firmware', stderr)

    def test_trackpad_firmware_is_the_one_its_node_names(self):
        # The multi-touch node's firmware-name decides the file, not the board.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.firmware(root, 'apple/tpmtfw-j700.bin')
            calls, stderr = self.admit(root, NEO, trackpad_firmware='apple/tpmtfw-j413.bin')
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertIn(b'trackpad firmware apple/tpmtfw-j413.bin missing', stderr)
            self.assertNotIn(b'tpmtfw-j700', stderr)

            vendor = root / 'firmware/vendor/apple/tpmtfw-j413.bin'
            vendor.parent.mkdir(parents=True)
            vendor.write_bytes(b'fixture')
            calls, stderr = self.admit(root, NEO)
            self.assertNotIn(b'trackpad firmware', stderr)
        # Without the property the driver sends no firmware: nothing to check,
        # even with no trackpad file for the board.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            calls, stderr = self.admit(root, M2)
            self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
            self.assertNotIn(b'trackpad firmware', stderr)

    def asmedia_bus(self, root, bound):
        pci = root / 'pci'
        device = pci / 'devices/0000:04:00.0'
        device.mkdir(parents=True)
        (device / 'vendor').write_text('0x1b21\n')
        (device / 'device').write_text('0x2142\n')
        if bound:
            (device / 'driver').mkdir()
        other = pci / 'devices/0000:03:00.0'
        other.mkdir()
        (other / 'vendor').write_text('0x1d6a\n')
        (other / 'device').write_text('0x04c0\n')
        (pci / 'drivers/xhci_hcd').mkdir(parents=True)
        (pci / 'drivers/xhci_hcd/bind').write_text('')
        return pci / 'drivers/xhci_hcd/bind'

    def test_xhci_pci_loads_before_an_optional_load_can_stop_admission(self):
        # Admission runs under set -e. A failed optional load (dockchannel-hid, aop, the
        # radio) must not leave every PCI xHCI without a driver, so xhci-pci comes first.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            device_tree(root, 'apple,j575c\0apple,t6041\0', trackpad=False)
            modprobe = root / 'modprobe'
            calls = root / 'module-calls'
            modprobe.write_text('#!/bin/sh\nprintf "%s\\n" "$1" >> "$AURORA_TEST_CALLS"\n'
                                '[ "$1" != aop ]\n')
            modprobe.chmod(0o755)
            env = dict(os.environ, AURORA_DT_ROOT=str(root / 'dt'),
                       AURORA_FIRMWARE_ROOT=str(root / 'firmware'), AURORA_MODPROBE=str(modprobe),
                       AURORA_SYS_MODULE=str(root / 'sys-module'), AURORA_TEST_CALLS=str(calls))
            result = subprocess.run(['sh', str(PACKAGE / 'aurora-peripheral-firmware.sh')],
                                    env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(calls.read_text().splitlines(), ['xhci-pci', 'dockchannel-hid', 'aop'])

    def test_xhci_pci_is_loaded_after_the_handoff_and_probes_once(self):
        # A modular xhci-pci probes the ASMedia controller when it is loaded here, after the
        # firmware is reachable: admission loads it and binds nothing itself.
        compatible = 'apple,j575c\0apple,t6041\0'
        for firmware in (True, False):
            with tempfile.TemporaryDirectory() as temporary, self.subTest(firmware=firmware):
                root = Path(temporary)
                bind = self.asmedia_bus(root, bound=False)
                (root / 'sys-module/xhci_pci').mkdir(parents=True)
                (root / 'sys-module/xhci_pci/initstate').write_text('live\n')
                if firmware:
                    self.firmware(root, 'asmedia/asm2214a-apple.bin')
                os.environ['AURORA_PCI_ROOT'] = str(root / 'pci')
                try:
                    calls, stderr = self.admit(root, compatible, trackpad=False)
                finally:
                    del os.environ['AURORA_PCI_ROOT']
                self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
                self.assertEqual(bind.read_text(), '')

    def test_builtin_xhci_pci_still_gets_its_asmedia_controller_bound(self):
        # LEGACY-BUILTIN-XHCI: a kernel with xhci-pci built in (no initstate) probed too early.
        compatible = 'apple,j575c\0apple,t6041\0'
        for bound, firmware, expected in [(False, True, '0000:04:00.0\n'), (True, True, ''),
                                          (False, False, '')]:
            with tempfile.TemporaryDirectory() as temporary, self.subTest(bound=bound, firmware=firmware):
                root = Path(temporary)
                bind = self.asmedia_bus(root, bound)
                (root / 'sys-module/xhci_pci').mkdir(parents=True)
                if firmware:
                    self.firmware(root, 'asmedia/asm2214a-apple.bin')
                os.environ['AURORA_PCI_ROOT'] = str(root / 'pci')
                try:
                    calls, stderr = self.admit(root, compatible, trackpad=False)
                finally:
                    del os.environ['AURORA_PCI_ROOT']
                self.assertEqual(calls, ['xhci-pci', 'dockchannel-hid', 'aop'])
                self.assertEqual(bind.read_text(), expected)
                self.assertEqual(b'probed with vendor firmware' in stderr, bool(expected))

    def test_xhci_pci_autoload_waits_for_admission(self):
        self.assertIn('blacklist xhci_pci', (PACKAGE / 'aurora-firmware-order.conf').read_text().splitlines())
        self.assertIn("  add_module 'xhci-pci?'", (PACKAGE / 'aurora-vendor.install').read_text().splitlines())

    def test_keyboard_driver_autoload_waits_for_admission(self):
        blacklist = (PACKAGE / 'aurora-firmware-order.conf').read_text().splitlines()
        self.assertIn('blacklist dockchannel-hid', blacklist)
        self.assertIn('  add_module dockchannel-hid', (PACKAGE / 'aurora-vendor.install').read_text().splitlines())

    def test_handoff_waits_for_the_esp_not_for_udev_to_settle(self):
        unit = (PACKAGE / 'aurora-vendor-firmware.service').read_text()
        self.assertNotIn('systemd-udev-settle', unit)
        self.assertNotIn('After=systemd-udevd.service systemd-udev-trigger.service', unit)
        for line in ('Wants=systemd-udevd.service systemd-udev-trigger.service',
                     'After=systemd-udevd.service'):
            self.assertIn(line, unit.splitlines())
        script = (PACKAGE / 'load-vendor-firmware').read_text()
        self.assertIn('udevadm wait --timeout=60 "$device"', script)
        self.assertNotIn('udevadm settle', script)
        # The keyboard is admitted before the disk unlock prompt, and the ESP
        # wait (60 s) ends inside systemd's default start timeout (90 s), so a
        # missing ESP cannot get the unit killed before admission.
        self.assertIn('cryptsetup-pre.target', unit.split('Before=', 1)[1].splitlines()[0].split())
        self.assertNotIn('TimeoutStartSec', unit)

    def esp_wait(self, root, appears_after, mode='initrd'):
        """Run the handoff while the ESP's device node shows up late or never.

        The fake udevadm honours --timeout in 50 ms ticks, so the 60 s bound
        is 3 s here; findmnt reports the ESP only once its node exists.
        """
        node = root / 'esp-node'
        esp = root / 'esp'
        (esp / 'vendorfw').mkdir(parents=True)
        (esp / 'vendorfw/firmware.cpio').write_bytes(b'fixture')
        tools = root / 'bin'
        tools.mkdir()
        for name, body in (
                ('udevadm', '[ "$1" = wait ] || exit 0\n'
                            'echo "udevadm $*" >> "$AURORA_TEST_CALLS"\n'
                            'ticks=${2#--timeout=}; ticks=$((ticks))\n'
                            'while [ ! -e "$AURORA_TEST_ESP_NODE" ]; do\n'
                            '  [ "$ticks" -gt 0 ] || exit 1\n'
                            '  sleep 0.05; ticks=$((ticks - 1))\n'
                            'done'),
                ('findmnt', f'[ -e "$AURORA_TEST_ESP_NODE" ] && echo "{esp}"'),
                ('mount', 'echo "mount $*" >> "$AURORA_TEST_CALLS"; exit 32'),
                ('cpio', 'echo cpio >> "$AURORA_TEST_CALLS"; mkdir -p vendorfw; '
                         'cat > vendorfw/.vendorfw.manifest'),
                ('modprobe', 'echo "modprobe $1" >> "$AURORA_TEST_CALLS"'),
                # The real admission script, installed executable by the package.
                ('admission', f'exec sh "{PACKAGE / "aurora-peripheral-firmware.sh"}"')):
            (tools / name).write_text(f'#!/bin/sh\n{body}\n')
            (tools / name).chmod(0o755)
        (root / 'property').write_bytes(b'5A1E0001-0000-4000-8000-00000000E5B0\0')
        (root / 'compatible').write_bytes(b'apple,j413\0apple,t8112\0')
        env = dict(
            os.environ,
            PATH=f'{tools}:{os.environ["PATH"]}',
            AURORA_ESP_PROPERTY=str(root / 'property'),
            AURORA_PERIPHERAL_ADMISSION=str(tools / 'admission'),
            AURORA_DT_COMPATIBLE=str(root / 'compatible'),
            AURORA_PCI_ROOT=str(root / 'pci'),
            AURORA_SYS_MODULE=str(root / 'sys-module'),
            AURORA_FIRMWARE_DESTINATION=str(root / 'destination'),
            AURORA_FIRMWARE_SEARCH_PATH=str(root / 'search-path'),
            AURORA_TEST_ESP_NODE=str(node),
            AURORA_TEST_CALLS=str(root / 'calls'),
        )
        start = time.monotonic()
        handoff = subprocess.Popen(['bash', str(PACKAGE / 'load-vendor-firmware'), mode], env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if appears_after is not None:
            time.sleep(appears_after)
            node.touch()
        stdout, stderr = handoff.communicate(timeout=30)
        elapsed = time.monotonic() - start
        return handoff.returncode, stderr, (root / 'calls').read_text().splitlines(), elapsed

    def test_late_esp_is_waited_for_and_its_firmware_reaches_the_keyboard_probe(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            status, stderr, calls, elapsed = self.esp_wait(root, appears_after=0.5)
            self.assertEqual(status, 0, stderr)
            # The firmware is unpacked before the keyboard driver probes.
            self.assertEqual(calls, [
                'udevadm wait --timeout=60 /dev/disk/by-partuuid/5a1e0001-0000-4000-8000-00000000e5b0',
                'cpio', 'modprobe xhci-pci', 'modprobe dockchannel-hid', 'modprobe aop'])
            self.assertEqual((root / 'search-path').read_text(), str(root / 'destination/vendorfw'))
            # The wait ends when the node appears, not at its bound.
            self.assertLess(elapsed, 2.5)

    def test_missing_esp_is_bounded_and_still_admits_the_keyboard(self):
        for mode, expected_status, message in (
                ('initrd', 0, b'handoff failed; the real root will retry it'),
                ('runtime', 1, b'handoff failed; admitting peripherals without it')):
            with tempfile.TemporaryDirectory() as temporary, self.subTest(mode=mode):
                root = Path(temporary)
                status, stderr, calls, elapsed = self.esp_wait(root, appears_after=None, mode=mode)
                self.assertEqual(status, expected_status, stderr)
                self.assertIn(message, stderr)
                self.assertEqual(calls, [
                    'udevadm wait --timeout=60 /dev/disk/by-partuuid/5a1e0001-0000-4000-8000-00000000e5b0',
                    'modprobe xhci-pci', 'modprobe dockchannel-hid', 'modprobe aop'])
                self.assertFalse((root / 'search-path').exists())
                # 60 ticks of 50 ms: the wait gives up at its bound.
                self.assertGreaterEqual(elapsed, 2.5)
                self.assertLess(elapsed, 10)

    def test_initrd_bundles_wireless_regulatory_db_and_rebuilds_on_upgrade(self):
        install_hook = (PACKAGE / 'aurora-vendor.install').read_text().splitlines()
        self.assertIn("  add_module 'mt7932-fullmac?'", install_hook)
        self.assertIn("  add_module 'mt7932_bt_pcie?'", install_hook)
        self.assertNotIn('  add_module mt7932-fullmac', install_hook)
        self.assertNotIn('  add_module mt7932_bt_pcie', install_hook)
        self.assertIn('  add_file /usr/lib/firmware/regulatory.db', install_hook)
        self.assertIn('  add_file /usr/lib/firmware/regulatory.db.p7s', install_hook)
        alpm_hook = (PACKAGE / 'aurora-firmware.hook').read_text().splitlines()
        for target in ('usr/lib/initcpio/install/aurora-vendor',
                       'usr/lib/firmware/regulatory.db',
                       'usr/lib/firmware/regulatory.db.p7s'):
            self.assertIn(f'Target = {target}', alpm_hook)
        self.assertIn('Exec = /usr/bin/mkinitcpio -P', alpm_hook)
        pkgbuild = (PACKAGE / 'PKGBUILD').read_text()
        self.assertIn("'wireless-regdb'", pkgbuild)
        self.assertIn("'aurora-firmware.hook'", pkgbuild)
        self.assertIn('install -Dm644 aurora-firmware.hook "$pkgdir/usr/share/libalpm/hooks/95-aurora-firmware.hook"',
                      pkgbuild)
        self.assertRegex(pkgbuild, r"(?m)^conflicts=\('asahi-fwextract' 'aurora-fwextract'\)$")
        self.assertRegex(pkgbuild, r"(?m)^replaces=\('asahi-fwextract' 'aurora-fwextract'\)$")

    def test_failed_firmware_handoff_still_admits_input(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            admission = root / 'admission'
            admission.write_text('#!/bin/sh\necho "$AURORA_ADMIT_BLUETOOTH" >> "$AURORA_TEST_CALLS"\n')
            admission.chmod(0o755)
            calls = root / 'admissions'
            env = dict(
                os.environ,
                AURORA_ESP_PROPERTY=str(root / 'missing-property'),
                AURORA_PERIPHERAL_ADMISSION=str(admission),
                AURORA_TEST_CALLS=str(calls),
            )
            script = PACKAGE / 'load-vendor-firmware'
            subprocess.run(['bash', str(script)], check=True, env=env, capture_output=True)
            self.assertEqual(calls.read_text().splitlines(), ['0'])

            calls.unlink()
            (root / 'property').write_bytes(b'not-a-partition-uuid\0')
            env['AURORA_ESP_PROPERTY'] = str(root / 'property')
            result = subprocess.run(['bash', str(script), 'runtime'], env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'handoff failed; admitting peripherals without it', result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ['1'])

            # The initrd leaves the verdict to the real root's retry: a failed
            # initrd unit would stay listed as failed after switch-root.
            calls.unlink()
            result = subprocess.run(['bash', str(script)], env=env, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b'handoff failed; the real root will retry it', result.stderr)
            self.assertEqual(calls.read_text().splitlines(), ['0'])

    def runtime_handoff(self, root, esp, cmdline=''):
        """The real-root retry, with the ESP already mounted at esp."""
        tools = root / 'bin'
        tools.mkdir()
        (root / 'cmdline').write_text(cmdline + '\n')
        for name, body in (('udevadm', 'exit 0'), ('findmnt', f'echo "{esp}"'),
                           ('mount', 'echo "mount $*" >> "$AURORA_TEST_CALLS"; exit 32'),
                           ('cpio', 'echo "cpio $*" >> "$AURORA_TEST_CALLS"; mkdir -p vendorfw; '
                                    'cat > vendorfw/.vendorfw.manifest')):
            (tools / name).write_text(f'#!/bin/sh\n{body}\n')
            (tools / name).chmod(0o755)
        admission = root / 'admission'
        admission.write_text('#!/bin/sh\necho "admit $AURORA_ADMIT_BLUETOOTH" >> "$AURORA_TEST_CALLS"\n')
        admission.chmod(0o755)
        (root / 'property').write_bytes(b'5A1E0001-0000-4000-8000-00000000E5B0\0')
        env = dict(
            os.environ,
            PATH=f'{tools}:{os.environ["PATH"]}',
            AURORA_ESP_PROPERTY=str(root / 'property'),
            AURORA_KERNEL_CMDLINE=str(root / 'cmdline'),
            AURORA_PERIPHERAL_ADMISSION=str(admission),
            AURORA_FIRMWARE_DESTINATION=str(root / 'destination'),
            AURORA_FIRMWARE_SEARCH_PATH=str(root / 'search-path'),
            AURORA_TEST_CALLS=str(root / 'calls'),
        )
        result = subprocess.run(['bash', str(PACKAGE / 'load-vendor-firmware'), 'runtime'], env=env,
                                capture_output=True)
        return result, (root / 'calls').read_text().splitlines()

    def test_runtime_retry_reads_the_mounted_esp(self):
        # The real root has the ESP mounted read-write; mounting it again
        # read-only is refused, so the retry must read it in place.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'esp/vendorfw').mkdir(parents=True)
            (root / 'esp/vendorfw/firmware.cpio').write_bytes(b'fixture')
            result, calls = self.runtime_handoff(root, root / 'esp')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(calls, ['cpio --quiet --extract --unconditional --no-absolute-filenames', 'admit 1'])
            self.assertEqual((root / 'destination/vendorfw/.vendorfw.manifest').read_bytes(), b'fixture')
            self.assertEqual((root / 'search-path').read_text(), str(root / 'destination/vendorfw'))

    def test_signed_boot_extracts_only_the_archive_it_binds(self):
        # A signed UKI's command line carries the archive's digest; the ESP is
        # outside the signature, so any other archive is refused before cpio
        # runs and the firmware search path is left alone.
        digest = 'sha256:' + hashlib.sha256(b'fixture').hexdigest()
        other = 'sha256:' + hashlib.sha256(b'replaced').hexdigest()
        cases = {
            'matching digest': (f'root=UUID=x aurora.vendorfw={digest} lockdown=integrity', 0),
            'other digest': (f'aurora.vendorfw={other}', 1),
            'no archive trusted': ('aurora.vendorfw=none', 1),
            'malformed digest': ('aurora.vendorfw=sha256:XYZ', 1),
            'empty value': ('quiet aurora.vendorfw= splash', 1),
            'unsigned boot': ('root=UUID=x', 0),
        }
        for name, (cmdline, status) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / 'esp/vendorfw').mkdir(parents=True)
                (root / 'esp/vendorfw/firmware.cpio').write_bytes(b'fixture')
                result, calls = self.runtime_handoff(root, root / 'esp', cmdline)
                destination = root / 'destination'
                self.assertEqual(result.returncode, status, result.stderr)
                self.assertFalse((destination / '.vendorfw.cpio').exists(), 'the private copy is removed')
                if status == 0:
                    self.assertEqual(calls, ['cpio --quiet --extract --unconditional --no-absolute-filenames',
                                             'admit 1'])
                    self.assertEqual((destination / 'vendorfw/.vendorfw.manifest').read_bytes(), b'fixture')
                    self.assertEqual((root / 'search-path').read_text(), str(destination / 'vendorfw'))
                else:
                    self.assertEqual(calls, ['admit 1'])
                    self.assertIn(b'<3>Aurora:', result.stderr)
                    self.assertFalse((destination / 'vendorfw').exists())
                    self.assertFalse((root / 'search-path').exists())

    def test_initrd_carries_the_digest_tools(self):
        install = (PACKAGE / 'aurora-vendor.install').read_text()
        for binary in ('cp', 'rm', 'sha256sum'):
            self.assertRegex(install, rf'for binary in [^;]*\b{binary}\b')

    def test_esp_without_vendor_firmware_admits_cleanly(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'esp').mkdir()
            result, calls = self.runtime_handoff(root, root / 'esp')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(b'the ESP has no vendor firmware; admitting peripherals without it', result.stderr)
            self.assertNotIn(b'handoff failed', result.stderr)
            self.assertEqual(calls, ['admit 1'])
            self.assertFalse((root / 'search-path').exists())

    def test_load_vendor_firmware_prefers_aurora_and_skips_degenerate(self):
        good = b'5A1E0001-0000-4000-8000-00000000E5B0\0'
        for case, aurora_val, asahi_val in (
            ('aurora only', good, None),
            ('asahi only', None, good),
            ('empty aurora', b'', good),
            ('nul aurora', b'\0', good),
            ('leading nul aurora', b'\0' + good, good),
            ('whitespace aurora', b'  \n\0', good),
            ('malformed aurora', b'not-a-uuid\0', good),
        ):
            with self.subTest(case), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / 'esp/vendorfw').mkdir(parents=True)
                (root / 'esp/vendorfw/firmware.cpio').write_bytes(b'fixture')
                chosen = root / 'chosen'
                chosen.mkdir()
                if aurora_val is not None:
                    (chosen / 'aurora,efi-system-partition').write_bytes(aurora_val)
                if asahi_val is not None:
                    (chosen / 'asahi,efi-system-partition').write_bytes(asahi_val)
                (root / 'cmdline').write_text('root=fstab\n')
                tools = root / 'bin'
                tools.mkdir()
                for name, body in (('udevadm', 'exit 0'), ('findmnt', f'echo "{root / "esp"}"'),
                                   ('mount', 'exit 32'),
                                   ('cpio', 'mkdir -p vendorfw; cat > vendorfw/.vendorfw.manifest')):
                    (tools / name).write_text(f'#!/bin/sh\n{body}\n')
                    (tools / name).chmod(0o755)
                admit = root / 'admit'
                admit.write_text('#!/bin/sh\nexit 0\n')
                admit.chmod(0o755)
                env = dict(os.environ, PATH=f'{tools}:{os.environ["PATH"]}',
                           AURORA_DEVICE_TREE_CHOSEN=str(chosen),
                           AURORA_KERNEL_CMDLINE=str(root / 'cmdline'),
                           AURORA_PERIPHERAL_ADMISSION=str(admit),
                           AURORA_FIRMWARE_DESTINATION=str(root / 'destination'),
                           AURORA_FIRMWARE_SEARCH_PATH=str(root / 'search-path'))
                env.pop('AURORA_ESP_PROPERTY', None)
                result = subprocess.run(['bash', str(PACKAGE / 'load-vendor-firmware'), 'runtime'],
                                        env=env, capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((root / 'destination/vendorfw/.vendorfw.manifest').read_bytes(), b'fixture')

    def test_asahi_scripts_functions_and_initcpio_hook_aurora_names(self):
        scripts_dir = PACKAGE.parent / 'update-aura'
        functions = scripts_dir / 'functions.sh'
        hook = (scripts_dir / 'initcpio-hook-aurora').read_text()
        self.assertNotIn(':: Asahi', hook)
        self.assertIn('/usr/share/aurora-vendor-firmware/functions.sh', hook)
        self.assertIn('aurora,efi-system-partition', hook)
        self.assertIn('asahi,efi-system-partition', hook)
        good = '5a1e0001-0000-4000-8000-00000000e5b0'
        other = '6b2f0002-0000-4000-8000-00000000e5b1'
        for name, aurora_val, asahi_val in (
            ('aurora only', good.encode() + b'\0', None),
            ('asahi only', None, good.encode() + b'\0'),
            ('both valid aurora wins', good.encode() + b'\0', other.encode() + b'\0'),
            ('empty aurora', b'', good.encode() + b'\0'),
            ('nul aurora', b'\0', good.encode() + b'\0'),
            ('leading nul aurora', b'\0' + other.encode(), good.encode() + b'\0'),
            ('whitespace aurora', b' \t\n\0', good.encode() + b'\0'),
            ('malformed aurora', b'not-a-uuid\0', good.encode() + b'\0'),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                chosen = root / 'proc/device-tree/chosen'
                chosen.mkdir(parents=True)
                if aurora_val is not None:
                    (chosen / 'aurora,efi-system-partition').write_bytes(aurora_val)
                if asahi_val is not None:
                    (chosen / 'asahi,efi-system-partition').write_bytes(asahi_val)
                res = subprocess.run(
                    ['sh', '-c', f'. "{functions}" && aurora_chosen_esp_uuid'],
                    env=dict(os.environ, AURORA_INITRD_ROOT=str(root)),
                    capture_output=True, text=True,
                )
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(res.stdout.strip(), good)


if __name__ == '__main__':
    unittest.main()
