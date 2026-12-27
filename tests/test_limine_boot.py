"""aurora-boot's opt-in move from GRUB to Limine: the U-Boot store editor, the command line, the ESP
copies and limine.conf, and the stage / confirm / undo flow, on synthetic ESPs."""
from pathlib import Path
import hashlib
import importlib.machinery
import importlib.util
import os
import platform
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
import uuid
import zlib

ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT / 'packages/aurora-boot'
PKGBUILD = (BOOT / 'PKGBUILD').read_text()
loader = importlib.machinery.SourceFileLoader('ubootvar', str(BOOT / 'aurora-ubootvar'))
spec = importlib.util.spec_from_loader('ubootvar', loader)
ubootvar = importlib.util.module_from_spec(spec)
loader.exec_module(ubootvar)

GLOBAL = uuid.UUID('8be4df61-93ca-11d2-aa0d-00e098032b8c').bytes_le
LOADER = uuid.UUID('4a67b082-0a4c-41cf-b6c7-440b29bb8c4f').bytes_le
OTHER = uuid.UUID('12345678-1234-5678-9abc-def012345678').bytes_le
LINUX = platform.system() == 'Linux'
UUID = '0f0e0d0c-0b0a-4908-8706-050403020100'


def store_bytes():
    """A store shaped like U-Boot's: media boot options at 0000.., BootOrder, odd-length data, padding."""
    def var(guid, name, data, pad=None):
        gap = (8 - (32 + 2 * (len(name) + 1) + len(data)) % 8) % 8
        return (guid, name, 7, 0, data, b'\0' * gap if pad is None else pad)
    entries = [var(GLOBAL, 'Boot0000', ubootvar.load_option('mmc 0', r'\EFI\BOOT\BOOTAA64.EFI') + b'\x01\x02\x03'),
               var(GLOBAL, 'Boot0001', ubootvar.load_option('usb 0', r'\EFI\BOOT\BOOTAA64.EFI')),
               var(GLOBAL, 'Boot0003', ubootvar.load_option('nvme 0', r'\EFI\BOOT\BOOTAA64.EFI')),
               var(GLOBAL, 'BootOrder', struct.pack('<3H', 0, 1, 3)),
               var(OTHER, 'Vendor', b'\x05\x06\x07')]
    # Padding that is not zero must survive a rebuild unchanged.
    g, n, a, t, d, p = entries[-1]
    entries[-1] = (g, n, a, t, d, b'\xaa' * len(p))
    return ubootvar.build(entries)


def run(args, env=None, check=True):
    return subprocess.run(args, env=env, check=check, capture_output=True, text=True)


class StoreEditorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name, 'ubootefi.var')
        self.original = store_bytes()
        self.store.write_bytes(self.original)

    def cli(self, *args, check=True):
        return run(['python3', str(BOOT / 'aurora-ubootvar'), '--store', str(self.store), *args], check=check)

    def vars(self):
        return {(g, n): d for g, n, _, _, d, _ in ubootvar.parse(self.store.read_bytes())}

    def test_rebuild_is_byte_identical(self):
        self.assertEqual(ubootvar.build(ubootvar.parse(self.original)), self.original)

    def test_bootnext_takes_the_first_unused_number_and_clears_back_to_the_original(self):
        self.assertEqual(self.cli('bootnext-set', 'Limine', r'\EFI\limine\BOOTAA64.EFI').stdout, '0002\n')
        v = self.vars()
        self.assertEqual(v[(GLOBAL, 'BootNext')], b'\x02\x00')
        option = v[(GLOBAL, 'Boot0002')]
        path = r'\EFI\limine\BOOTAA64.EFI'.encode('utf-16le') + b'\0\0'
        dp = bytes([4, 4]) + struct.pack('<H', 4 + len(path)) + path + bytes([0x7f, 0xff, 4, 0])
        self.assertEqual(option, struct.pack('<IH', 1, len(dp)) + 'Limine\0'.encode('utf-16le') + dp)
        # Every other variable, BootOrder included, is untouched: U-Boot falls back to it.
        before = {(g, n): d for g, n, _, _, d, _ in ubootvar.parse(self.original)}
        self.assertEqual({k: d for k, d in v.items() if k not in ((GLOBAL, 'Boot0002'), (GLOBAL, 'BootNext'))}, before)
        self.cli('bootnext-clear', '0002')
        self.assertEqual(self.store.read_bytes(), self.original)
        self.assertFalse(Path(str(self.store) + '.new').exists())

    def test_clear_keeps_a_bootnext_that_names_another_option(self):
        self.cli('bootnext-set', 'Limine', r'\EFI\limine\BOOTAA64.EFI')
        self.cli('bootnext-clear', '0007')
        self.assertIn((GLOBAL, 'BootNext'), self.vars())
        self.assertIn((GLOBAL, 'Boot0002'), self.vars())

    def test_oneshot_sets_reads_and_clears(self):
        self.assertEqual(self.cli('oneshot', 'get').stdout, '\n')
        self.assertEqual(self.cli('oneshot', 'set', 'Aurora-linux-aurora').stdout, 'Aurora-linux-aurora\n')
        self.assertEqual(self.vars()[(LOADER, 'LoaderEntryOneShot')], 'Aurora-linux-aurora\0'.encode('utf-16le'))
        self.cli('oneshot', 'clear')
        self.assertEqual(self.store.read_bytes(), self.original)

    def test_a_damaged_store_is_refused_and_left_alone(self):
        damaged = bytearray(self.original)
        damaged[-1] ^= 1
        self.store.write_bytes(damaged)
        self.assertNotEqual(self.cli('bootnext-set', 'Limine', r'\x', check=False).returncode, 0)
        self.assertEqual(self.store.read_bytes(), bytes(damaged))


def write(path, data, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data) if isinstance(data, bytes) else path.write_text(data)
    path.chmod(mode)
    return path


class Fixture(unittest.TestCase):
    """A root with GRUB's defaults, fstab, two kernels in /boot, and an ESP holding GRUB and U-Boot's store."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        r = self.root = Path(tmp.name)
        self.grub = write(r / 'etc/default/grub', 'GRUB_TIMEOUT=5\nGRUB_TIMEOUT_STYLE=menu\n'
                          'GRUB_CMDLINE_LINUX="rootflags=subvol=root"\n'
                          'GRUB_CMDLINE_LINUX_DEFAULT="quiet loglevel=3 console=tty0"\n')
        dropins = r / 'etc/default/grub.d'
        for f in (BOOT / '40-aurora-console.cfg', BOOT / '45-aurora-mte.cfg',
                  ROOT / 'packages/linux-aurora/50-aurora-user4k.cfg'):
            write(dropins / f.name, f.read_text())
        self.fstab = write(r / 'etc/fstab', f'# root\nUUID={UUID} / btrfs rw,noatime,compress=zstd:1,subvol=/root 0 0\n'
                           'UUID=ABCD-1234 /boot/efi vfat rw 0 2\n')
        write(r / 'etc/os-release', 'NAME="Aurora Linux"\nID=aurora\n')
        for k, rel in (('linux-aurora', '7.3.0'), ('linux-aurora-trial', '7.4.0')):
            write(r / f'usr/lib/modules/{rel}/pkgbase', k + '\n')
            write(r / f'boot/vmlinuz-{k}', f'IMAGE {k}'.encode())
            write(r / f'boot/initramfs-{k}.img', f'INITRD {k}'.encode())
        write(r / 'usr/lib/modules/6.0.0-orphan/pkgbase', 'linux-gone\n')
        self.limine = write(r / 'usr/share/limine/BOOTAA64.EFI', b'LIMINE EFI limine.conf')
        self.esp = r / 'boot/efi'
        self.grub_efi = write(self.esp / 'EFI/BOOT/BOOTAA64.EFI', b'GRUB EFI')
        self.store = write(self.esp / 'ubootefi.var', store_bytes())
        self.efivars = r / 'sys/firmware/efi/efivars'
        self.efivars.mkdir(parents=True)
        # Stand-ins for the commands that touch the mount table and units; each logs its call.
        self.bin = r / 'bin'
        self.log = r / 'calls'
        for name, out in (('mountpoint', ''), ('findmnt', 'echo /dev/esp'), ('umount', ''), ('mount', ''),
                          ('fsck.vfat', ''), ('systemctl', '')):
            write(self.bin / name, f'#!/bin/sh\necho "{name} $*" >> {self.log}\n{out}\n', 0o755)
        # An ESP fixture shares the host filesystem. Only flush individual fixture files.
        write(self.bin / 'sync', '#!/bin/sh\n[ "$#" = 0 ] && exit 0\n[ "$1" = -f ] && exit 0\nexec /usr/bin/sync "$@"\n', 0o755)
        # systemd's stub and binutils, as far as a UKI build reads them: a 0x1000 SectionAlignment, a last
        # section ending at 0x5100, and an objcopy that writes each added section with its address.
        self.uki_stub = write(r / 'usr/lib/systemd/boot/efi/linuxaa64.efi.stub', b'STUB')
        write(self.bin / 'objdump', '#!/bin/sh\ncase "$1" in\n'
              '  -p) printf "SectionAlignment\\t00001000\\n" ;;\n'
              '  -h) printf "  4 .sdmagic 00000030  0000000000004000  0000000000004000  00004000  2**2\\n'
              '  5 .data    00000100  0000000000005000  0000000000005000  00005000  2**2\\n" ;;\nesac\n', 0o755)
        write(self.bin / 'objcopy', '#!/usr/bin/env python3\nimport sys\n'
              'a = sys.argv[1:]; out = [open(a[0], "rb").read()]; assert a[1] == "-p"\n'
              'vma = {v.split("=")[0]: v.split("=")[1] for k, v in zip(a[2:-1], a[3:-1]) if k == "--change-section-vma"}\n'
              'for k, v in zip(a[2:-1], a[3:-1]):\n'
              '    if k == "--add-section":\n'
              '        n, f = v.split("=", 1); out.append(f"|{n}@{vma[n]}|".encode() + open(f, "rb").read())\n'
              'open(a[-1], "wb").write(b"".join(out))\n', 0o755)
        self.env = dict(os.environ, PATH=f'{self.bin}:{os.environ["PATH"]}', ESP=str(self.esp),
                        AURORA_LIMINE_LIB=str(BOOT), AURORA_LIMINE_CMDLINE=str(BOOT / 'aurora-limine-cmdline'),
                        AURORA_LIMINE_GRUB_DEFAULT=str(self.grub), AURORA_LIMINE_GRUB_CFG=str(self.grub),
                        AURORA_LIMINE_GRUB_DROPINS=str(dropins), AURORA_LIMINE_FSTAB=str(self.fstab),
                        AURORA_LIMINE_BOOT=str(r / 'boot'), AURORA_LIMINE_MODULES=str(r / 'usr/lib/modules'),
                        AURORA_LIMINE_EFI=str(self.limine), AURORA_LIMINE_OS_RELEASE=str(r / 'etc/os-release'),
                        AURORA_LIMINE_EFIVARS=str(self.efivars),
                        AURORA_OMARCHY_LIMINE_GATE=str(r / 'var/lib/omarchy/limine.enabled'),
                        AURORA_LIMINE_MONITOR_FREE=str(r / 'usr/share/aura/monitor-free'),
                        AURORA_LIMINE_COMPATIBLE=str(r / 'proc/device-tree/compatible'),
                        AURORA_LIMINE_UKI_STUB=str(self.uki_stub),
                        AURORA_LIMINE_KEEP_OFF=str(r / 'etc/aurora/no-previous-kernel'),
                        AURORA_LIMINE_KEPT_MODULES=str(r / 'usr/lib/aurora/previous-modules'),
                        AURORA_LIMINE_MODULES_CLEANUP=str(r / 'usr/lib/systemd/system/linux-modules-cleanup.service'))

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []


class CmdlineTests(Fixture):
    def cmdline(self, check=True):
        return run([str(BOOT / 'aurora-limine-cmdline')], self.env, check=check)

    def test_line_is_the_one_grub_mkconfig_would_boot(self):
        self.assertEqual(self.cmdline().stdout.split(),
                         f'root=UUID={UUID} rw rootflags=subvol=root plymouth.ignore-serial-consoles user4k=on '
                         'quiet loglevel=3 console=tty0'.split())

    def test_extra_rootflags_are_kept_and_words_not_repeated(self):
        write(self.grub, 'GRUB_CMDLINE_LINUX="root=/dev/sda rootflags=subvol=other,ssd ro quiet"\n'
              'GRUB_CMDLINE_LINUX_DEFAULT="quiet user4k=off"\n')
        self.assertEqual(self.cmdline().stdout.split(),
                         f'root=UUID={UUID} rw rootflags=subvol=root,ssd quiet plymouth.ignore-serial-consoles user4k=off'.split())

    def test_grub_subvolume_is_used_when_fstab_names_none(self):
        write(self.fstab, f'UUID={UUID} / btrfs rw 0 0\n')
        self.assertIn(' rootflags=subvol=root ', ' ' + self.cmdline().stdout + ' ')

    def test_no_root_uuid_prints_nothing_and_fails(self):
        write(self.fstab, '/dev/nvme0n1p5 / btrfs rw 0 0\n')
        result = self.cmdline(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')


class OmarchyGateTests(Fixture):
    def test_update_and_initcpio_post_yield_when_omarchy_limine_gate_is_present(self):
        write(self.esp / 'Aurora/limine/state', 'native\n')
        menu = write(self.esp / 'limine.conf', 'interface_branding: Omarchy Bootloader\n')
        write(self.root / 'var/lib/omarchy/limine.enabled', '')

        # aurora-limine-update exits 0 without touching the ESP.
        before = sorted(p.relative_to(self.esp) for p in self.esp.rglob('*'))
        result = run([str(BOOT / 'aurora-limine-update')], self.env)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(menu.read_text(), 'interface_branding: Omarchy Bootloader\n')
        self.assertEqual(sorted(p.relative_to(self.esp) for p in self.esp.rglob('*')), before)

        # Independently prove aurora-limine.initcpio-post exits before invoking the updater.
        spy_log = self.root / 'spy.log'
        spy = write(self.root / 'bin/spy-update', f'#!/bin/sh\necho called >> {spy_log}\nexit 99\n', 0o755)
        post = str(BOOT / 'aurora-limine.initcpio-post')
        env = dict(self.env, AURORA_LIMINE_UPDATE=str(spy))
        boot = self.root / 'boot'
        result = run([post, str(boot / 'vmlinuz-linux-aurora'),
                      str(boot / 'initramfs-linux-aurora.img'), ''], env)
        self.assertEqual(result.returncode, 0)
        self.assertFalse(spy_log.exists())
        self.assertEqual(menu.read_text(), 'interface_branding: Omarchy Bootloader\n')
        self.assertEqual(self.calls(), [])

    def test_migrate_refuses_mutations_and_disables_confirm_when_omarchy_owns_limine(self):
        original = self.store.read_bytes()
        num = run([str(BOOT / 'aurora-ubootvar'), '--store', str(self.store),
                   'bootnext-set', 'Limine', r'\EFI\limine\BOOTAA64.EFI'], self.env).stdout.strip()
        write(self.esp / 'Aurora/limine/state', 'pending\n')
        write(self.esp / 'Aurora/limine/bootnext', f'{num}\n')
        menu = write(self.esp / 'limine.conf', 'interface_branding: Omarchy Bootloader\n')
        uki = write(self.esp / 'EFI/Linux/omarchy_linux-aurora.efi', b'UKI')
        write(self.root / 'var/lib/omarchy/limine.enabled', '')

        migrate = str(BOOT / 'aurora-limine-migrate')
        self.assertEqual(run([migrate, '--status'], self.env).stdout, 'omarchy\n')
        self.assertNotEqual(run([migrate], self.env, check=False).returncode, 0)
        self.assertNotEqual(run([migrate, '--undo'], self.env, check=False).returncode, 0)
        self.assertEqual(menu.read_text(), 'interface_branding: Omarchy Bootloader\n')
        self.assertEqual(uki.read_bytes(), b'UKI')

        # --confirm clears Aurora's BootNext, cleans the ESP dirty bit, disables the confirm unit, and leaves Omarchy's ESP untouched.
        res = run([migrate, '--confirm'], self.env)
        self.assertEqual(res.returncode, 0)
        self.assertFalse((self.esp / 'Aurora/limine/bootnext').exists())
        self.assertEqual(self.store.read_bytes(), original)
        self.assertIn('fsck.vfat -a /dev/esp', self.calls())
        self.assertIn('systemctl disable aurora-limine-confirm.service', self.calls())
        self.assertEqual(menu.read_text(), 'interface_branding: Omarchy Bootloader\n')
        self.assertEqual(uki.read_bytes(), b'UKI')

    def test_omarchy_confirm_keeps_marker_on_store_failure_and_disables_unit(self):
        num = run([str(BOOT / 'aurora-ubootvar'), '--store', str(self.store),
                   'bootnext-set', 'Limine', r'\EFI\limine\BOOTAA64.EFI'], self.env).stdout.strip()
        before_store = self.store.read_bytes()
        pending = write(self.esp / 'Aurora/limine/bootnext', f'{num}\n')
        write(self.root / 'var/lib/omarchy/limine.enabled', '')

        stub = self.root / 'stub-fail-ubootvar'
        stub.mkdir()
        write(stub / 'aurora-ubootvar', '#!/bin/sh\nexit 42\n', 0o755)
        env = dict(self.env, AURORA_LIMINE_LIB=str(stub))

        res = run([str(BOOT / 'aurora-limine-migrate'), '--confirm'], env, check=False)
        self.assertEqual(res.returncode, 42)
        self.assertTrue(pending.exists())
        self.assertEqual(self.store.read_bytes(), before_store)
        self.assertIn('systemctl disable aurora-limine-confirm.service', self.calls())

    def test_omarchy_confirm_preserves_reused_owner_bootnext_and_handles_remount_failure(self):
        # Owner reused option 0002 for their own one-shot while a stale marker remained.
        num = run([str(BOOT / 'aurora-ubootvar'), '--store', str(self.store),
                   'bootnext-set', 'OwnerOS', r'\EFI\owner\BOOTAA64.EFI'], self.env).stdout.strip()
        owner_store = self.store.read_bytes()
        write(self.esp / 'Aurora/limine/state', 'switched\n')
        pending = write(self.esp / 'Aurora/limine/bootnext', f'{num}\n')
        write(self.root / 'var/lib/omarchy/limine.enabled', '')
        write(self.bin / 'mount', '#!/bin/sh\nexit 33\n', 0o755)

        res = run([str(BOOT / 'aurora-limine-migrate'), '--confirm'], self.env, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertFalse(pending.exists())
        self.assertEqual(self.store.read_bytes(), owner_store)
        self.assertIn('systemctl disable aurora-limine-confirm.service', self.calls())


@unittest.skipUnless(LINUX, 'aurora-limine-update uses GNU stat and df')
class UpdateTests(Fixture):
    def update(self, check=True):
        return run([str(BOOT / 'aurora-limine-update')], self.env, check=check)

    def test_does_nothing_on_an_install_that_did_not_opt_in(self):
        before = sorted(p.relative_to(self.esp) for p in self.esp.rglob('*'))
        self.update()
        self.assertEqual(sorted(p.relative_to(self.esp) for p in self.esp.rglob('*')), before)
        self.assertEqual(self.calls(), [])

    def test_pending_copies_kernels_writes_the_menu_and_keeps_grub_in_the_slot(self):
        write(self.esp / 'Aurora/limine/state', 'pending\n')
        write(self.esp / 'Aurora/limine/linux-gone/Image', b'old')
        self.update()
        for k in ('linux-aurora', 'linux-aurora-trial'):
            self.assertEqual((self.esp / f'Aurora/limine/{k}/Image').read_bytes(), f'IMAGE {k}'.encode())
            self.assertEqual((self.esp / f'Aurora/limine/{k}/initramfs.img').read_bytes(), f'INITRD {k}'.encode())
        self.assertFalse((self.esp / 'Aurora/limine/linux-gone').exists())
        self.assertEqual((self.esp / 'EFI/limine/BOOTAA64.EFI').read_bytes(), self.limine.read_bytes())
        self.assertEqual(self.grub_efi.read_bytes(), b'GRUB EFI')
        line = (f'root=UUID={UUID} rw rootflags=subvol=root plymouth.ignore-serial-consoles user4k=on '
                'quiet loglevel=3 console=tty0')
        conf = (self.esp / 'limine.conf').read_text()
        self.assertEqual(conf.split('\n', 1)[1], f'''timeout: 1
quiet: yes
default_entry: 1
remember_last_entry: no

/Aurora Linux (linux-aurora)
  protocol: linux
  path: boot():/Aurora/limine/linux-aurora/Image
  module_path: boot():/Aurora/limine/linux-aurora/initramfs.img
  cmdline: {line}

/Aurora Linux (linux-aurora-trial)
  protocol: linux
  path: boot():/Aurora/limine/linux-aurora-trial/Image
  module_path: boot():/Aurora/limine/linux-aurora-trial/initramfs.img
  cmdline: {line}

/GRUB (previous boot menu)
  protocol: efi
  path: boot():/EFI/BOOT/BOOTAA64.EFI
''')
        self.assertNotIn('dtb_path', conf)
        self.assertEqual(list(self.esp.rglob('*.new')), [])

    def test_switched_refreshes_the_slot_and_chains_the_saved_grub(self):
        write(self.esp / 'Aurora/limine/state', 'switched\n')
        write(self.esp / 'EFI/grub/grubaa64.efi', b'GRUB EFI')
        self.update()
        self.assertEqual(self.grub_efi.read_bytes(), self.limine.read_bytes())
        self.assertFalse((self.esp / 'EFI/limine').exists())
        self.assertTrue((self.esp / 'limine.conf').read_text().endswith('  path: boot():/EFI/grub/grubaa64.efi\n'))

    def test_native_installs_limine_without_grub_entry(self):
        self.grub_efi.unlink()
        write(self.esp / 'Aurora/limine/state', 'native\n')
        self.update()
        self.assertEqual(self.grub_efi.read_bytes(), self.limine.read_bytes())
        conf = (self.esp / 'limine.conf').read_text()
        self.assertIn('protocol: linux', conf)
        self.assertNotIn('/GRUB', conf)
        self.assertNotIn('protocol: efi', conf)
        self.assertNotIn('dtb_path', conf)

    def ctxr(self, *compatible, monitor_free=True):
        """A native install, aura monitor-free or not, on a Mac with these root compatibles (none: no devicetree)."""
        self.grub_efi.unlink()
        write(self.esp / 'Aurora/limine/state', 'native\n')
        if monitor_free:
            write(self.root / 'usr/share/aura/monitor-free', b'')
        if compatible:
            write(self.root / 'proc/device-tree/compatible', b''.join(c.encode() + b'\0' for c in compatible))

    def test_a_ctxr_window_boots_each_kernel_as_a_uki_first(self):
        self.ctxr('apple,j704', 'apple,t8142', 'apple,arm-platform')
        self.update()
        line = (f'root=UUID={UUID} rw rootflags=subvol=root plymouth.ignore-serial-consoles user4k=on '
                'quiet loglevel=3 console=tty0')
        for k, rel in (('linux-aurora', '7.3.0'), ('linux-aurora-trial', '7.4.0')):
            # Sections at the 0x1000 boundaries after the stub's last one (0x5100), each after the one before.
            self.assertEqual((self.esp / f'Aurora/limine/{k}/linux.efi').read_bytes(), b''.join([
                b'STUB',
                b'|.osrel@0x6000|VERSION_ID=' + rel.encode() + b'\nNAME="Aurora Linux"\nID=aurora\n',
                b'|.uname@0x7000|' + rel.encode(),
                b'|.cmdline@0x8000|' + line.encode() + b'\n\0',
                b'|.linux@0x9000|IMAGE ' + k.encode(),
                b'|.initrd@0xa000|INITRD ' + k.encode()]))
            # The protocol: linux copies stay, as the fallback entries.
            self.assertEqual((self.esp / f'Aurora/limine/{k}/Image').read_bytes(), f'IMAGE {k}'.encode())
        conf = (self.esp / 'limine.conf').read_text()
        self.assertEqual(conf.split('\n', 1)[1], f'''timeout: 1
quiet: yes
default_entry: 1
remember_last_entry: no

/Aurora Linux (linux-aurora, UKI)
  protocol: efi
  path: boot():/Aurora/limine/linux-aurora/linux.efi

/Aurora Linux (linux-aurora-trial, UKI)
  protocol: efi
  path: boot():/Aurora/limine/linux-aurora-trial/linux.efi

/Aurora Linux (linux-aurora)
  protocol: linux
  path: boot():/Aurora/limine/linux-aurora/Image
  module_path: boot():/Aurora/limine/linux-aurora/initramfs.img
  cmdline: {line}

/Aurora Linux (linux-aurora-trial)
  protocol: linux
  path: boot():/Aurora/limine/linux-aurora-trial/Image
  module_path: boot():/Aurora/limine/linux-aurora-trial/initramfs.img
  cmdline: {line}
''')
        self.assertEqual(list(self.esp.rglob('*.new')), [])

    def test_a_uki_names_the_kernel_in_boot_beside_restored_modules(self):
        # kernel-modules-hook puts the replaced kernel's directory back under the same package name.
        self.ctxr('apple,j704', 'apple,t8142', 'apple,arm-platform')
        modules = self.root / 'usr/lib/modules'
        shutil.rmtree(modules / '7.3.0')
        for installed, restored in (('7.4.0-aurora3', '7.3.0-1-90-ARCH'), ('7.3.0-1-90-ARCH', '7.4.0-aurora3')):
            with self.subTest(installed=installed):
                for rel, image in ((installed, b'IMAGE linux-aurora'), (restored, b'IMAGE replaced')):
                    write(modules / rel / 'pkgbase', 'linux-aurora\n')
                    write(modules / rel / 'vmlinuz', image)
                self.update()
                uki = (self.esp / 'Aurora/limine/linux-aurora/linux.efi').read_bytes()
                self.assertIn(b'|.uname@0x7000|' + installed.encode() + b'|', uki)

    def test_an_image_build_without_a_devicetree_boots_ukis(self):
        self.ctxr()
        self.update()
        self.assertTrue((self.esp / 'Aurora/limine/linux-aurora/linux.efi').is_file())
        self.assertIn('/Aurora Linux (linux-aurora, UKI)\n  protocol: efi\n', (self.esp / 'limine.conf').read_text())

    def test_macbook_neo_t8140_boots_ukis(self):
        self.ctxr('apple,j700', 'apple,t8140', 'apple,arm-platform')
        self.update()
        self.assertTrue((self.esp / 'Aurora/limine/linux-aurora/linux.efi').is_file())
        self.assertIn('/Aurora Linux (linux-aurora, UKI)\n  protocol: efi\n', (self.esp / 'limine.conf').read_text())

    def test_no_ctxr_window_keeps_linux_entries_and_drops_old_ukis(self):
        for compatible, monitor_free in ((('apple,j274', 'apple,t8103'), True),
                                         (('apple,j704', 'apple,t8142'), False)):
            with self.subTest(compatible=compatible, monitor_free=monitor_free):
                self.setUp()
                self.ctxr(*compatible, monitor_free=monitor_free)
                write(self.esp / 'Aurora/limine/linux-aurora/linux.efi', b'old UKI')
                self.update()
                self.assertFalse((self.esp / 'Aurora/limine/linux-aurora/linux.efi').exists())
                conf = (self.esp / 'limine.conf').read_text()
                self.assertNotIn('protocol: efi', conf)
                self.assertNotIn('UKI', conf)

    def test_a_kernel_update_needs_room_for_one_staged_copy_at_a_time(self):
        # A kernel update on a near-full ESP: each copy is staged beside the old one and renamed over it, so
        # the peak is the largest new file (the UKI) plus the 4 MiB margin, not every changed copy at once.
        mib = 1 << 20
        self.ctxr('apple,j716s', 'apple,t6050')
        write(self.root / 'boot/vmlinuz-linux-aurora', b'I' * 3 * mib)
        write(self.root / 'boot/initramfs-linux-aurora.img', b'R' * 2 * mib)
        for avail, fits in ((10 * mib, True), (8 * mib, False)):
            with self.subTest(avail=avail):
                for name, size in (('Image', 3), ('initramfs.img', 2), ('linux.efi', 5)):
                    write(self.esp / f'Aurora/limine/linux-aurora/{name}', b'o' * size * mib)
                write(self.esp / 'limine.conf', 'previous menu\n')
                write(self.bin / 'df', f'#!/bin/sh\necho Avail\necho {avail}\n', 0o755)
                result = self.update(check=False)
                image = (self.esp / 'Aurora/limine/linux-aurora/Image').read_bytes()
                if fits:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(image, b'I' * 3 * mib)
                    self.assertIn('protocol: efi', (self.esp / 'limine.conf').read_text())
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('linux-aurora/linux.efi needs', result.stderr)
                    self.assertEqual(image, b'o' * 3 * mib)
                    self.assertEqual((self.esp / 'limine.conf').read_text(), 'previous menu\n')
                self.assertEqual(list(self.esp.rglob('*.new')), [])

    def crowded_window(self):
        # Start from a dual-format menu, as installed by the previous package.
        self.ctxr('apple,j713', 'apple,t8132')
        self.update()
        write(self.root / 'proc/device-tree/chosen/aurora,ctxr-exec-window', struct.pack('>QQ', 1, 1))
        self.kdir = self.esp / 'Aurora/limine'
        self.menu = self.esp / 'limine.conf'
        self.efi = self.kdir / 'linux-aurora/linux.efi'
        self.raw = self.efi.with_name('Image')
        self.old = self.efi.read_bytes()
        write(self.root / 'boot/vmlinuz-linux-aurora', b'upgraded')
        # Real staging needs a UKI plus margin. Report room only after reclaim,
        # and fail if the old menu still names a removed copy at the second check.
        write(self.bin / 'df', f"""#!/bin/sh
echo Avail
if [ -f "{self.raw}" ]; then
    echo 4194304
else
    grep -q 'protocol: linux' "{self.menu}" && exit 1
    echo 8388608
fi
""", 0o755)

    def test_live_window_recovers_uki_space_and_refreshes_both_kernels(self):
        self.crowded_window()
        self.update()
        self.assertIn(b'upgraded', self.efi.read_bytes())
        self.assertEqual(self.menu.read_text().count('protocol: efi'), 2)
        self.assertNotIn('protocol: linux', self.menu.read_text())
        self.assertEqual(list(self.kdir.glob('*/Image')), [])
        self.assertEqual(list(self.kdir.glob('*/initramfs.img')), [])
        self.update()
        self.assertFalse(self.raw.exists())

    def test_removing_a_kernel_reclaims_its_space_before_the_second_check(self):
        self.crowded_window()
        (self.root / 'usr/lib/modules/7.4.0/pkgbase').unlink()
        trial = self.kdir / 'linux-aurora-trial'
        write(self.bin / 'df', f"""#!/bin/sh
echo Avail
if [ -d "{trial}" ]; then
    echo 4194304
else
    grep -q 'linux-aurora-trial' "{self.menu}" && exit 1
    echo 8388608
fi
""", 0o755)
        self.update()
        self.assertFalse(trial.exists())
        self.assertNotIn('linux-aurora-trial', self.menu.read_text())
        self.assertIn(b'upgraded', self.efi.read_bytes())

    def test_failed_compact_menu_write_preserves_all_old_copies(self):
        self.crowded_window()
        before = self.menu.read_bytes()
        write(self.bin / 'sync', '#!/bin/sh\ncase "$*" in *limine.conf.new) exit 1 ;; esac\n', 0o755)
        result = self.update(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot write', result.stderr)
        self.assertEqual(self.menu.read_bytes(), before)
        self.assertTrue(self.raw.exists())
        self.assertEqual(self.efi.read_bytes(), self.old)
        self.assertFalse(list(self.esp.rglob('*.new')))

    def test_directory_flush_failure_prevents_pruning(self):
        self.crowded_window()
        write(self.bin / 'sync', '#!/bin/sh\n[ "$1" != -f ]\n', 0o755)
        result = self.update(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot flush', result.stderr)
        self.assertTrue(self.raw.exists())
        self.assertEqual(self.efi.read_bytes(), self.old)

    def test_partial_rebuild_cannot_drop_a_fallback_to_make_room(self):
        self.crowded_window()
        (self.root / 'boot/initramfs-linux-aurora-trial.img').unlink()
        before = self.menu.read_bytes()
        self.assertNotEqual(self.update(check=False).returncode, 0)
        self.assertEqual(self.menu.read_bytes(), before)
        self.assertTrue((self.kdir / 'linux-aurora-trial/linux.efi').is_file())
        self.assertTrue(self.raw.exists())

    def check_incomplete_fallback(self):
        before = self.menu.read_bytes()
        trial = self.kdir / 'linux-aurora-trial/linux.efi'
        old = trial.read_bytes()
        for room in ('4194304', '8388608'):
            with self.subTest(room=room):
                write(self.bin / 'df', f'#!/bin/sh\necho Avail\necho {room}\n', 0o755)
                self.assertNotEqual(self.update(check=False).returncode, 0)
                self.assertEqual(self.menu.read_bytes(), before)
                self.assertEqual(trial.read_bytes(), old)
                self.assertEqual(self.efi.read_bytes(), self.old)
                self.assertTrue(self.raw.exists())

    def test_installed_kernel_without_either_boot_file_keeps_fallback(self):
        self.crowded_window()
        write(self.root / 'usr/lib/modules/7.4.0/vmlinuz', b'installed')
        (self.root / 'boot/vmlinuz-linux-aurora-trial').unlink()
        (self.root / 'boot/initramfs-linux-aurora-trial.img').unlink()
        self.check_incomplete_fallback()

    def test_empty_boot_input_cannot_replace_a_working_uki(self):
        self.crowded_window()
        for filename in ('initramfs-linux-aurora-trial.img', 'vmlinuz-linux-aurora-trial'):
            with self.subTest(filename=filename):
                src = self.root / 'boot' / filename
                original = src.read_bytes()
                src.write_bytes(b'')
                self.check_incomplete_fallback()
                src.write_bytes(original)

    def test_reclaim_never_publishes_an_incomplete_uki_menu(self):
        self.crowded_window()
        self.efi.unlink()
        before = self.menu.read_bytes()
        self.assertNotEqual(self.update(check=False).returncode, 0)
        self.assertEqual(self.menu.read_bytes(), before)
        self.assertTrue(self.raw.exists())

    def test_still_short_after_reclaim_preserves_ukis_and_grub(self):
        self.crowded_window()
        write(self.kdir / 'state', 'switched\n')
        write(self.esp / 'EFI/grub/grubaa64.efi', b'GRUB EFI')
        write(self.bin / 'df', '#!/bin/sh\necho Avail\necho 4194304\n', 0o755)
        result = self.update(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('linux.efi needs', result.stderr)
        self.assertIn('boot():/EFI/grub/grubaa64.efi', self.menu.read_text())
        self.assertNotIn('protocol: linux', self.menu.read_text())
        self.assertEqual(self.efi.read_bytes(), self.old)
        self.assertFalse(list(self.esp.rglob('*.new')))

    def test_unowned_menu_is_not_replaced_to_reclaim_space(self):
        self.crowded_window()
        self.menu.write_text('custom menu\n')
        self.assertNotEqual(self.update(check=False).returncode, 0)
        self.assertEqual(self.menu.read_text(), 'custom menu\n')
        self.assertTrue(self.raw.exists())
        self.assertEqual(self.efi.read_bytes(), self.old)

    def test_pending_migration_keeps_raw_copies_even_with_a_live_window(self):
        self.crowded_window()
        write(self.kdir / 'state', 'pending\n')
        (self.bin / 'df').unlink()
        self.update()
        self.assertIn('protocol: linux', self.menu.read_text())
        self.assertEqual(self.raw.read_bytes(), b'upgraded')

    def test_image_build_keeps_linux_entries_on_a_window_host(self):
        self.crowded_window()
        (self.bin / 'df').unlink()
        run([str(BOOT / 'aurora-limine-update'), '--no-clean'], self.env)
        self.assertIn('protocol: linux', self.menu.read_text())
        self.assertIn('user4k=on', self.menu.read_text())
        self.assertEqual(self.raw.read_bytes(), b'upgraded')

    def test_failed_uki_write_after_reclaim_retains_previous_uki(self):
        self.crowded_window()
        write(self.bin / 'sync', '#!/bin/sh\ncase "$*" in *linux.efi.new) exit 1 ;; esac\n', 0o755)
        result = self.update(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot write', result.stderr)
        self.assertFalse(self.raw.exists())
        self.assertEqual(self.efi.read_bytes(), self.old)
        self.assertIn('boot():/Aurora/limine/linux-aurora/linux.efi', self.menu.read_text())
        self.assertFalse(list(self.esp.rglob('*.new')))

    def test_reclaim_leaves_unrelated_files_intact(self):
        self.crowded_window()
        other = write(self.kdir / 'linux-old/notes', b'keep')
        stale = write(other.with_name('linux.efi'), b'stale')
        self.update()
        self.assertFalse(stale.exists())
        self.assertEqual(other.read_bytes(), b'keep')

    def test_a_refresh_that_changes_no_copy_needs_no_room(self):
        self.ctxr('apple,j704', 'apple,t8142')
        self.update()
        write(self.bin / 'df', '#!/bin/sh\necho Avail\necho 1048576\n', 0o755)
        self.update()

    def test_uki_build_uses_posix_awk_without_strtonum(self):
        self.ctxr('apple,j704', 'apple,t8142')
        real_awk = shutil.which('awk')
        self.assertIsNotNone(real_awk)
        write(self.bin / 'awk', '#!/bin/sh\n'
              'for arg in "$@"; do\n'
              '  case "$arg" in *strtonum*) echo "awk: function strtonum never defined" >&2; exit 2 ;; esac\n'
              'done\n'
              f'exec "{real_awk}" "$@"\n', 0o755)
        self.update()
        uki = (self.esp / 'Aurora/limine/linux-aurora/linux.efi').read_bytes()
        self.assertIn(b'|.osrel@0x6000|', uki)
        self.assertIn(b'|.linux@', uki)
        self.assertIn(b'|.initrd@', uki)

    def test_old_ukis_stay_until_the_menu_without_them_is_in_place(self):
        self.ctxr('apple,j704', 'apple,t8142', monitor_free=False)
        old = write(self.esp / 'Aurora/limine/linux-aurora/linux.efi', b'old UKI')
        write(self.bin / 'sync', '#!/bin/sh\ncase "$*" in *limine.conf.new) exit 1 ;; esac\n', 0o755)
        result = self.update(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(old.read_bytes(), b'old UKI')

    def test_a_failed_uki_build_replaces_no_uki(self):
        self.ctxr('apple,j704', 'apple,t8142')
        self.update()
        before = {k: (self.esp / f'Aurora/limine/{k}/linux.efi').read_bytes()
                  for k in ('linux-aurora', 'linux-aurora-trial')}
        self.grub.write_text(self.grub.read_text().replace('loglevel=3', 'loglevel=4'))
        objcopy = self.bin / 'objcopy'
        write(self.bin / 'objcopy.real', objcopy.read_bytes(), 0o755)
        write(objcopy, '#!/bin/sh\ncase "$*" in *linux-aurora-trial*) exit 1 ;; esac\n'
              f'exec {self.bin}/objcopy.real "$@"\n', 0o755)
        result = self.update(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('cannot build the UKI of linux-aurora-trial', result.stderr)
        for k, data in before.items():
            self.assertEqual((self.esp / f'Aurora/limine/{k}/linux.efi').read_bytes(), data)

    def test_built_ukis_are_removed_when_a_write_fails(self):
        self.ctxr('apple,j704', 'apple,t8142')
        tmp = self.root / 'tmp'
        tmp.mkdir()
        write(self.bin / 'sync', '#!/bin/sh\ncase "$*" in *linux.efi.new) exit 1 ;; esac\n', 0o755)
        result = run([str(BOOT / 'aurora-limine-update')], dict(self.env, TMPDIR=str(tmp)), check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(tmp.iterdir()), [])

    def test_a_ctxr_window_without_systemds_stub_leaves_the_menu_alone(self):
        self.ctxr('apple,j704', 'apple,t8142')
        self.uki_stub.unlink()
        write(self.esp / 'limine.conf', 'previous menu\n')
        result = self.update(check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('linuxaa64.efi.stub is missing', result.stderr)
        self.assertEqual((self.esp / 'limine.conf').read_text(), 'previous menu\n')

    def test_mkinitcpio_post_hook_refreshes_esp_after_direct_keymap_rebuild(self):
        # Initial native install populates the ESP with the original initramfs.
        boot = self.root / 'boot'
        self.grub_efi.unlink()
        write(self.esp / 'Aurora/limine/state', 'native\n')
        self.update()
        esp_initrd = self.esp / 'Aurora/limine/linux-aurora/initramfs.img'
        self.assertEqual(esp_initrd.read_bytes(), b'INITRD linux-aurora')

        # Simulate aurora-firstboot changing the console keymap and invoking mkinitcpio -P
        # directly outside pacman: the mkinitcpio post hook must refresh the ESP copy.
        write(boot / 'initramfs-linux-aurora.img', b'INITRD linux-aurora KEYMAP=de-latin1')
        post = str(BOOT / 'aurora-limine.initcpio-post')
        env = dict(self.env, AURORA_LIMINE_UPDATE=str(BOOT / 'aurora-limine-update'))

        # Fallback and out-of-/boot images are ignored.
        run([post, str(boot / 'vmlinuz-linux-aurora'),
             str(boot / 'initramfs-linux-aurora-fallback.img'), ''], env)
        run([post, str(boot / 'vmlinuz-linux-aurora'), '/tmp/custom.img', ''], env)
        self.assertEqual(esp_initrd.read_bytes(), b'INITRD linux-aurora')

        # In an image-build chroot (/run/systemd/system absent), refresh copies with --no-clean.
        self.log.unlink(missing_ok=True)
        absent_systemd = str(self.root / 'no-systemd')
        chroot_env = dict(env, AURORA_LIMINE_SYSTEMD_RUN=absent_systemd)
        run([post, str(boot / 'vmlinuz-linux-aurora'),
             str(boot / 'initramfs-linux-aurora.img'), ''], chroot_env)
        self.assertEqual(esp_initrd.read_bytes(), b'INITRD linux-aurora KEYMAP=de-latin1')
        self.assertNotIn('umount', ' '.join(self.calls()))

        # On a booted system (/run/systemd/system present), refresh copies and run clean pass.
        self.log.unlink(missing_ok=True)
        write(boot / 'initramfs-linux-aurora.img', b'INITRD linux-aurora KEYMAP=fr')
        systemd_run = self.root / 'run-systemd'
        systemd_run.mkdir()
        live_env = dict(env, AURORA_LIMINE_SYSTEMD_RUN=str(systemd_run))
        run([post, str(boot / 'vmlinuz-linux-aurora'),
             str(boot / 'initramfs-linux-aurora.img'), ''], live_env)
        self.assertEqual(esp_initrd.read_bytes(), b'INITRD linux-aurora KEYMAP=fr')
        self.assertIn('umount', ' '.join(self.calls()))

    def test_a_shown_grub_menu_stays_shown(self):
        write(self.grub, self.grub.read_text().replace('GRUB_TIMEOUT=5', 'GRUB_TIMEOUT=7'))
        write(self.esp / 'Aurora/limine/state', 'pending\n')
        self.update()
        head = (self.esp / 'limine.conf').read_text().splitlines()[1:3]
        self.assertEqual(head, ['timeout: 7', 'default_entry: 1'])

    def test_unset_grub_timeout_vars_still_produce_quiet_one_second_menu(self):
        write(self.grub, 'GRUB_CMDLINE_LINUX="rootflags=subvol=root"\n'
              'GRUB_CMDLINE_LINUX_DEFAULT="quiet loglevel=3 console=tty0"\n')
        write(self.esp / 'Aurora/limine/state', 'pending\n')
        self.update()
        head = (self.esp / 'limine.conf').read_text().splitlines()[1:4]
        self.assertEqual(head, ['timeout: 1', 'quiet: yes', 'default_entry: 1'])

    def test_a_failed_command_line_leaves_the_menu_alone(self):
        write(self.esp / 'Aurora/limine/state', 'pending\n')
        menu = write(self.esp / 'limine.conf', 'previous menu\n')
        write(self.fstab, '')
        self.assertNotEqual(self.update(check=False).returncode, 0)
        self.assertEqual(menu.read_text(), 'previous menu\n')


@unittest.skipUnless(LINUX, 'aurora-limine-update uses GNU stat and df')
class MigrateTests(Fixture):
    def migrate(self, *args, check=True):
        return run([str(BOOT / 'aurora-limine-migrate'), *args], self.env, check=check)

    def boot_through_limine(self):
        write(self.efivars / f'LoaderEntrySelected-{uuid.UUID(bytes_le=LOADER)}',
              b'\x06\0\0\0' + 'Aurora-Linux-linux-aurora\0'.encode('utf-16le'))

    def bootnext(self):
        v = {(g, n): d for g, n, _, _, d, _ in ubootvar.parse(self.store.read_bytes())}
        return v.get((GLOBAL, 'BootNext')), v.get((GLOBAL, 'Boot0002'))

    def test_stage_confirm_undo(self):
        original = self.store.read_bytes()
        self.migrate()
        self.assertEqual(self.migrate('--status').stdout, 'pending\n')
        self.assertEqual(self.bootnext()[0], b'\x02\x00')
        self.assertEqual(self.grub_efi.read_bytes(), b'GRUB EFI')          # GRUB stays U-Boot's loader
        self.assertEqual((self.esp / 'EFI/limine/BOOTAA64.EFI').read_bytes(), self.limine.read_bytes())
        self.assertIn('systemctl enable aurora-limine-confirm.service', self.calls())
        self.assertIn('fsck.vfat -a /dev/esp', self.calls())

        self.boot_through_limine()
        self.migrate('--confirm')
        self.assertEqual(self.migrate('--status').stdout, 'switched\n')
        self.assertEqual(self.grub_efi.read_bytes(), self.limine.read_bytes())
        self.assertEqual((self.esp / 'EFI/grub/grubaa64.efi').read_bytes(), b'GRUB EFI')
        self.assertIn('path: boot():/EFI/grub/grubaa64.efi', (self.esp / 'limine.conf').read_text())
        self.assertFalse((self.esp / 'EFI/limine').exists())
        self.assertEqual(self.store.read_bytes(), original)
        self.assertEqual(self.calls()[-1], 'systemctl disable aurora-limine-confirm.service')

        self.migrate('--undo')
        self.assertEqual(self.migrate('--status').stdout, 'none\n')
        self.assertEqual(self.grub_efi.read_bytes(), b'GRUB EFI')
        for gone in ('limine.conf', 'Aurora/limine', 'EFI/grub/grubaa64.efi', 'EFI/limine'):
            self.assertFalse((self.esp / gone).exists(), gone)
        self.assertEqual(self.store.read_bytes(), original)

    def test_a_boot_that_did_not_come_through_limine_leaves_grub(self):
        original = self.store.read_bytes()
        self.migrate()
        self.migrate('--confirm')
        self.assertEqual(self.grub_efi.read_bytes(), b'GRUB EFI')
        self.assertFalse((self.esp / 'EFI/grub/grubaa64.efi').exists())
        self.assertEqual(self.store.read_bytes(), original)
        self.assertEqual(self.migrate('--status').stdout, 'pending\n')
        # It can be staged again, and backed out.
        self.migrate()
        self.assertEqual(self.bootnext()[0], b'\x02\x00')
        self.migrate('--undo')
        self.assertEqual(self.store.read_bytes(), original)
        self.assertFalse((self.esp / 'limine.conf').exists())

    def test_confirm_without_a_staged_move_does_nothing(self):
        self.boot_through_limine()
        self.migrate('--confirm')
        self.assertEqual(self.grub_efi.read_bytes(), b'GRUB EFI')
        self.assertEqual(self.calls(), ['systemctl disable aurora-limine-confirm.service'])

    def test_a_menu_it_did_not_write_is_left_alone(self):
        for menu in ('limine.conf', 'EFI/BOOT/limine.conf'):
            with self.subTest(menu=menu):
                f = write(self.esp / menu, 'someone else\n')
                self.assertNotEqual(self.migrate(check=False).returncode, 0)
                self.assertEqual(f.read_text(), 'someone else\n')
                self.assertEqual(self.bootnext(), (None, None))
                f.unlink()

    def test_unmounted_esp_is_refused(self):
        write(self.bin / 'mountpoint', '#!/bin/sh\nexit 1\n', 0o755)
        self.assertNotEqual(self.migrate(check=False).returncode, 0)
        self.assertFalse((self.esp / 'Aurora').exists())

    def test_failed_trial_efi_write_cleans_up_and_recovers_on_retry(self):
        original = self.store.read_bytes()
        real_install = shutil.which('install')
        fail_flag = self.root / 'fail-efi'
        fail_flag.write_text('1\n')
        write(self.bin / 'install',
              f'#!/bin/sh\n'
              f'if [ -f "{fail_flag}" ]; then\n'
              f'  for a in "$@"; do\n'
              f'    case "$a" in */EFI/limine/BOOTAA64.EFI.new) exit 1 ;; esac\n'
              f'  done\n'
              f'fi\n'
              f'exec "{real_install}" "$@"\n', 0o755)

        self.assertNotEqual(self.migrate(check=False).returncode, 0)
        self.assertEqual(self.migrate('--status').stdout, 'none\n')
        self.assertEqual(self.grub_efi.read_bytes(), b'GRUB EFI')
        self.assertEqual(self.store.read_bytes(), original)
        for gone in ('limine.conf', 'Aurora/limine', 'EFI/limine'):
            self.assertFalse((self.esp / gone).exists(), gone)

        # Once the write recovers, retrying stages, confirms and undoes cleanly.
        fail_flag.unlink()
        self.migrate()
        self.assertEqual(self.migrate('--status').stdout, 'pending\n')
        self.assertEqual((self.esp / 'EFI/limine/BOOTAA64.EFI').read_bytes(), self.limine.read_bytes())
        self.assertEqual(self.bootnext()[0], b'\x02\x00')
        self.boot_through_limine()
        self.migrate('--confirm')
        self.assertEqual(self.migrate('--status').stdout, 'switched\n')
        self.migrate('--undo')
        self.assertEqual(self.migrate('--status').stdout, 'none\n')
        self.assertEqual(self.store.read_bytes(), original)

    def test_failed_update_after_menu_write_cleans_up_and_recovers_on_retry(self):
        # Even if an update fails after writing ESP/limine.conf, migrate removes staging files so retry works.
        stub = self.root / 'stub-lib'
        stub.mkdir()
        for f in ('aurora-limine-cmdline', 'aurora-ubootvar', 'aurora-limine-update'):
            shutil.copy2(BOOT / f, stub / f)
        fail_flag = self.root / 'fail-after-menu'
        fail_flag.write_text('1\n')
        write(stub / 'aurora-limine-update',
              f'#!/bin/bash\n'
              f'if [[ -f "{fail_flag}" ]]; then\n'
              f'  echo "partial menu" > "$ESP/limine.conf"\n'
              f'  exit 1\n'
              f'fi\n'
              f'exec "{BOOT / "aurora-limine-update"}" "$@"\n', 0o755)
        env = dict(self.env, AURORA_LIMINE_LIB=str(stub))

        self.assertNotEqual(run([str(BOOT / 'aurora-limine-migrate')], env, check=False).returncode, 0)
        self.assertEqual(run([str(BOOT / 'aurora-limine-migrate'), '--status'], env).stdout, 'none\n')
        for gone in ('limine.conf', 'Aurora/limine', 'EFI/limine'):
            self.assertFalse((self.esp / gone).exists(), gone)

        fail_flag.unlink()
        run([str(BOOT / 'aurora-limine-migrate')], env)
        self.assertEqual(run([str(BOOT / 'aurora-limine-migrate'), '--status'], env).stdout, 'pending\n')
        run([str(BOOT / 'aurora-limine-migrate'), '--undo'], env)
        self.assertEqual(run([str(BOOT / 'aurora-limine-migrate'), '--status'], env).stdout, 'none\n')

    def test_existing_unowned_trial_dirs_are_refused_and_preserved(self):
        original = self.store.read_bytes()
        # Preseed EFI/limine with both BOOTAA64.EFI and an unrelated EFI app, plus break cmdline derivation.
        existing_boot = write(self.esp / 'EFI/limine/BOOTAA64.EFI', b'CUSTOM LIMINE')
        unrelated = write(self.esp / 'EFI/limine/other.efi', b'OTHER APP')
        write(self.fstab, '')

        self.assertNotEqual(self.migrate(check=False).returncode, 0)
        self.assertEqual(self.migrate('--status').stdout, 'none\n')
        self.assertEqual(existing_boot.read_bytes(), b'CUSTOM LIMINE')
        self.assertEqual(unrelated.read_bytes(), b'OTHER APP')
        self.assertEqual(self.grub_efi.read_bytes(), b'GRUB EFI')
        self.assertEqual(self.store.read_bytes(), original)
        self.assertFalse((self.esp / 'Aurora/limine').exists())

        # Also refuse a pre-existing Aurora/limine directory that lacks a migration state marker.
        shutil.rmtree(self.esp / 'EFI/limine')
        custom_dir = write(self.esp / 'Aurora/limine/notes.txt', 'keep\n')
        self.assertNotEqual(self.migrate(check=False).returncode, 0)
        self.assertEqual(self.migrate('--status').stdout, 'none\n')
        self.assertEqual(custom_dir.read_text(), 'keep\n')
        self.assertEqual(self.grub_efi.read_bytes(), b'GRUB EFI')
        self.assertEqual(self.store.read_bytes(), original)


    def test_native_install_refuses_undo_and_noop_stages(self):
        write(self.esp / 'Aurora/limine/state', 'native\n')
        self.assertEqual(self.migrate('--status').stdout, 'native\n')
        self.assertEqual(self.migrate().returncode, 0)
        self.assertNotEqual(self.migrate('--undo', check=False).returncode, 0)
        self.assertEqual(self.migrate('--status').stdout, 'native\n')


class PackageTests(unittest.TestCase):
    def test_local_sources_match_their_checksums(self):
        sources = re.search(r'(?s)\nsource=\((.*?)\)\n', PKGBUILD).group(1).replace("'", '').split()
        sums = re.search(r'(?s)\nsha256sums=\((.*?)\)\n', PKGBUILD).group(1).replace("'", '').split()
        self.assertEqual(len(sources), len(sums))
        for source, digest in zip(sources, sums):
            with self.subTest(source=source):
                self.assertEqual(hashlib.sha256((BOOT / source).read_bytes()).hexdigest(), digest)

    def test_limine_is_a_dependency_without_grub_and_never_pinned(self):
        depends = re.search(r"depends=\((.*?)\)", PKGBUILD).group(1).split()
        self.assertIn("'limine'", depends)
        self.assertNotIn("'grub'", depends)

    def test_hook_runs_after_every_initramfs_rebuild(self):
        self.assertIn('"$pkgdir/usr/share/libalpm/hooks/99-aurora-limine.hook"', PKGBUILD)
        self.assertIn('install -Dm755 aurora-limine.initcpio-post "$pkgdir/usr/lib/initcpio/post/95-aurora-limine"', PKGBUILD)
        rebuilders = []
        for pkgbuild in (ROOT / 'packages').glob('*/PKGBUILD'):
            for m in re.finditer(r'install -Dm644 "?(?:\$srcdir/)?([\w.-]+)"? "\$pkgdir/usr/share/libalpm/hooks/([\w.-]+)"',
                                 pkgbuild.read_text()):
                if re.search(r'(?m)^Exec = .*mkinitcpio', (pkgbuild.parent / m.group(1)).read_text()):
                    rebuilders.append(m.group(2))
        self.assertIn('95-aurora-boot.hook', rebuilders)
        for name in rebuilders + ['90-mkinitcpio-install.hook']:
            self.assertLess(name, '99-aurora-limine.hook')
        hook = (BOOT / 'aurora-limine.hook').read_text()
        self.assertIn('Type = Package\nTarget = limine\n', hook)
        self.assertIn('Target = usr/share/aura/monitor-free\n', hook)
        self.assertIn('Target = usr/lib/systemd/boot/efi/linuxaa64.efi.stub\n', hook)
        self.assertIn('Target = usr/lib/aurora/aurora-limine-*\n', hook)
        self.assertIn('Exec = /usr/lib/aurora/aurora-limine-update\n', hook)

    def test_migration_is_opt_in(self):
        # No install scriptlet or preset stages it; the confirm unit is enabled only by the command itself.
        self.assertNotRegex(PKGBUILD, r'(?m)^install=')
        for preset in BOOT.glob('*.preset'):
            self.assertNotIn('aurora-limine', preset.read_text())
        self.assertIn('ExecStart=/usr/lib/aurora/aurora-limine-migrate --confirm',
                      (BOOT / 'aurora-limine-confirm.service').read_text())


    def test_mte_dropin_silent_without_dt_and_gates_only_t8142(self):
        cfg = BOOT / '45-aurora-mte.cfg'
        for shell in ('sh', 'bash'):
            r = subprocess.run(
                [shell, '-c', f'GRUB_CMDLINE_LINUX="rootflags=subvol=root"; GRUB_CMDLINE_LINUX_DEFAULT="quiet"; . "{cfg}"; printf "%s" "$GRUB_CMDLINE_LINUX"'],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(r.stderr, '')
            self.assertEqual(r.stdout, 'rootflags=subvol=root')
        text = cfg.read_text()
        with tempfile.TemporaryDirectory() as d:
            for compat, expect in (
                (b'apple,j704\x00apple,t8142\x00', 'rootflags=subvol=root arm64.nomte'),
                (b'apple,k114s\x00apple,t6050\x00', 'rootflags=subvol=root'),
            ):
                fake = Path(d) / 'compatible'
                fake.write_bytes(compat)
                patched = Path(d) / '45.cfg'
                patched.write_text(text.replace('/proc/device-tree/compatible', str(fake)))
                r = subprocess.run(
                    ['sh', '-c', f'GRUB_CMDLINE_LINUX="rootflags=subvol=root"; GRUB_CMDLINE_LINUX_DEFAULT="quiet"; . "{patched}"; . "{patched}"; printf "%s" "$GRUB_CMDLINE_LINUX"'],
                    capture_output=True, text=True, check=True,
                )
                self.assertEqual(r.stderr, '')
                self.assertEqual(r.stdout, expect)

if __name__ == '__main__':
    unittest.main()
