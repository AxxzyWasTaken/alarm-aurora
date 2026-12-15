"""aurora-limine-check: the read-only check that Aurora's Limine boots the installed default kernel, on
synthetic ESPs that aurora-limine-update wrote, then broke: missing, empty, stale and wrong entries."""
from pathlib import Path
import os
import struct
import subprocess
import unittest

import test_limine_boot as lb
from test_limine_boot import BOOT, PKGBUILD, UUID, run, write

CHECK = str(BOOT / 'aurora-limine-check')

# objcopy as far as a UKI build uses it, writing a real PE image: one section per --add-section.
PE_OBJCOPY = r'''#!/usr/bin/env python3
import struct, sys
a = sys.argv[1:]; assert a[1] == "-p"
secs = [v.split("=", 1) for k, v in zip(a[2:-1], a[3:-1]) if k == "--add-section"]
data = [open(f, "rb").read() for _, f in secs]
table = 0x40 + 24 + 40 * len(secs); ptr = table
hdr = bytearray(b"MZ" + bytes(0x3a) + struct.pack("<I", 0x40))
hdr += b"PE\0\0" + struct.pack("<HHIIIHH", 0xaa64, len(secs), 0, 0, 0, 0, 0)
for (name, _), d in zip(secs, data):
    hdr += name.encode().ljust(8, b"\0") + struct.pack("<IIIIIIHHI", len(d), 0, len(d), ptr, 0, 0, 0, 0, 0)
    ptr += len(d)
open(a[-1], "wb").write(bytes(hdr) + b"".join(data))
'''


@unittest.skipUnless(lb.LINUX, 'aurora-limine-update uses GNU stat and df')
class CheckTests(lb.Fixture):
    ctxr = lb.UpdateTests.ctxr

    def setUp(self):
        super().setUp()
        write(self.bin / 'objcopy', PE_OBJCOPY, 0o755)
        self.env.update(AURORA_LIMINE_RUNNING_RELEASE='7.3.0')
        self.uki = self.esp / 'Aurora/limine/linux-aurora/linux.efi'

    def update(self):
        run([str(BOOT / 'aurora-limine-update')], self.env)
        self.log.unlink(missing_ok=True)

    def check(self, *args):
        return run([CHECK, *args], self.env, check=False)

    def assert_fails(self, needle, *args):
        r = self.check(*args)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(needle, r.stdout)
        return r

    def native(self):
        self.ctxr('apple,j775c', 'apple,t6050', 'apple,arm-platform')
        self.update()

    def snapshot(self):
        return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(self.esp.rglob('*')) if p.is_file()}

    def test_a_fresh_native_ctxr_install_passes_and_nothing_is_written(self):
        self.native()
        before = self.snapshot()
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('ok: default entry 1: /Aurora Linux (linux-aurora, UKI)', r.stdout)
        self.assertIn('ok: .uname 7.3.0', r.stdout)
        self.assertIn('ok: command line current', r.stdout)
        self.assertNotIn('FAIL', r.stdout)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.calls(), [])

    def test_a_missing_or_empty_uki_fails(self):
        self.native()
        self.uki.write_bytes(b'')
        self.assert_fails('linux.efi is missing or empty')
        self.uki.unlink()
        self.assert_fails('linux.efi is missing or empty')

    def test_a_file_that_is_not_a_uki_fails(self):
        self.native()
        self.uki.write_bytes(b'not a PE image')
        self.assert_fails('is not a UKI')
        # Cut off inside the COFF header, right after the PE signature.
        self.uki.write_bytes(b'MZ' + bytes(0x3a) + struct.pack('<I', 0x40) + b'PE\0\0' + bytes(4))
        r = self.assert_fails('is not a UKI')
        self.assertNotIn('Traceback', r.stderr)

    def test_a_kernel_or_initramfs_newer_than_the_uki_is_stale(self):
        self.native()
        write(self.root / 'boot/vmlinuz-linux-aurora', b'IMAGE linux-aurora, rebuilt')
        self.assert_fails('.linux differs from')
        self.update()
        self.assertEqual(self.check().returncode, 0)
        write(self.root / 'boot/initramfs-linux-aurora.img', b'INITRD regenerated')
        self.assert_fails('.initrd differs from')

    def test_a_new_release_of_the_default_kernel_makes_the_uki_stale(self):
        self.native()
        (self.root / 'usr/lib/modules/7.3.0').rename(self.root / 'usr/lib/modules/7.3.1')
        r = self.assert_fails(".uname '7.3.0', but linux-aurora is release 7.3.1")
        self.assertIn('info: running 7.3.0; the next default boot starts 7.3.1', r.stdout)

    def test_a_changed_command_line_makes_the_uki_stale(self):
        self.native()
        with self.grub.open('a') as f:
            f.write('GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n')
        self.assert_fails('is not the current')

    def test_boot_copy_differing_from_the_release_vmlinuz_fails(self):
        self.native()
        write(self.root / 'usr/lib/modules/7.3.0/vmlinuz', b'IMAGE linux-aurora')
        self.assertEqual(self.check().returncode, 0)
        write(self.root / 'usr/lib/modules/7.3.0/vmlinuz', b'IMAGE from a newer package')
        self.assert_fails('/boot is stale')

    def test_a_default_that_is_not_the_first_kernel_fails(self):
        self.native()
        conf = self.esp / 'limine.conf'
        conf.write_text(conf.read_text().replace('default_entry: 1', 'default_entry: 2'))
        self.assert_fails("default entry 2 is '/Aurora Linux (linux-aurora-trial, UKI)'")
        conf.write_text(conf.read_text().replace('default_entry: 2', 'default_entry: 9'))
        self.assert_fails('default_entry 9 names no entry')

    def test_a_raw_kernel_default_under_a_ctxr_window_fails(self):
        self.native()
        conf = self.esp / 'limine.conf'
        text = conf.read_text()
        head, rest = text.split('\n/', 1)
        blocks = ['/' + b for b in rest.split('\n\n/')]
        raw = [b for b in blocks if b.startswith('/Aurora Linux (linux-aurora)\n')][0]
        conf.write_text(head + '\n' + raw + '\n')
        self.assert_fails("default entry 1 is '/Aurora Linux (linux-aurora)'")

    def test_remember_last_entry_and_a_hand_edited_menu_warn(self):
        self.native()
        conf = self.esp / 'limine.conf'
        conf.write_text(conf.read_text().replace('remember_last_entry: no', 'remember_last_entry: yes')
                        .replace('# Written by', '# Edited, was written by'))
        r = self.check()
        self.assertEqual(r.returncode, 0)
        self.assertIn('warn: remember_last_entry is on', r.stdout)
        self.assertIn('was not written by aurora-limine-update', r.stdout)

    def test_limine_in_the_slot_must_be_the_installed_binary(self):
        self.native()
        write(self.esp / 'EFI/BOOT/BOOTAA64.EFI', b'GRUB EFI')
        self.assert_fails('EFI/BOOT/BOOTAA64.EFI is not')

    def test_a_raw_kernel_install_without_ctxr_window_passes_and_goes_stale(self):
        self.grub_efi.unlink()
        write(self.esp / 'Aurora/limine/state', 'native\n')
        self.update()
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn('ok: default entry 1: /Aurora Linux (linux-aurora)', r.stdout)
        write(self.root / 'boot/vmlinuz-linux-aurora', b'IMAGE newer')
        self.assert_fails('stale copy')

    def test_pending_one_shot_and_package_owner_are_reported(self):
        self.native()
        run([str(BOOT / 'aurora-ubootvar'), '--store', str(self.store), 'oneshot', 'set',
             'Aurora-Linux--linux-aurora-trial,-UKI-'], self.env)
        write(self.bin / 'pacman', '#!/bin/sh\necho linux-aurora\n', 0o755)
        r = self.check()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn('info: one-shot entry Aurora-Linux--linux-aurora-trial,-UKI- boots next, once', r.stdout)
        self.assertIn('/usr/lib/modules/7.3.0 belongs to linux-aurora', r.stdout)

    def test_installs_without_aurora_limine_are_skipped_unless_required(self):
        r = self.check()
        self.assertEqual((r.returncode, r.stdout.split(':')[0]), (0, 'skip'))
        self.assertEqual(self.check('--require').returncode, 1)
        self.native()
        write(self.root / 'var/lib/omarchy/limine.enabled', '')
        r = self.check()
        self.assertEqual(r.returncode, 0)
        self.assertIn('Omarchy owns Limine', r.stdout)
        self.assertEqual(self.check('--bogus').returncode, 2)


REAL_STUB = Path('/usr/lib/systemd/boot/efi/linuxaa64.efi.stub')


@unittest.skipUnless(lb.LINUX and REAL_STUB.is_file(), "needs systemd's aarch64 stub and binutils")
class RealUkiTests(CheckTests):
    """The same install with a UKI built by the real stub and objcopy: the check reads real PE sections."""
    def setUp(self):
        super().setUp()
        for tool in ('objcopy', 'objdump'):
            (self.bin / tool).unlink()
        self.env.update(AURORA_LIMINE_UKI_STUB=str(REAL_STUB))


class CheckPackageTests(unittest.TestCase):
    def test_installed_beside_the_other_limine_tools(self):
        self.assertIn('aurora-limine-oneshot aurora-limine-check; do', PKGBUILD)
        self.assertIn('ln -s ../lib/aurora/aurora-limine-check "$pkgdir/usr/bin/aurora-limine-check"', PKGBUILD)


if __name__ == '__main__':
    unittest.main()
