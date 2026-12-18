"""The shared Stage 2 updater on Arch's layout.

test_bootchain.py is fedora-aurora's suite for the shared bootchain.py and
runs unchanged. These cases cover what bootchain_arch.py changes (flat dtbs
directories, /boot/vmlinuz-<pkgbase>, no /boot/dtb, the pacman refusal) and
repeat the trial transactions on that layout: arm, commit on the trial boot,
keep the live image after a fallback, the guard's reboot, the DT ABI guard and
an aura update on the same kernel after a commit.
"""
import gzip
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    'bootchain_arch', Path(os.environ.get('BOOTCHAIN_ARCH_MODULE', PACKAGE / 'bootchain_arch.py')))
arch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(arch)
bootchain = arch.bootchain


class ArchCommit(unittest.TestCase):
    def test_wait_probe_waits_and_does_nothing_else(self):
        # aurora-stage2-commit runs --wait-probe before update-aura takes its lock.
        with patch('sys.argv', ['bootchain_arch.py', '--wait-probe']), \
                patch.object(arch.ArchUpdate, 'wait_probe') as wait, \
                patch.object(arch.ArchUpdate, 'commit') as commit, \
                patch.object(arch.ArchUpdate, 'apply') as apply:
            self.assertEqual(arch.main(), 0)
        wait.assert_called_once_with()
        commit.assert_not_called()
        apply.assert_not_called()

    def test_commit_script_waits_for_probing_before_the_commit(self):
        script = (PACKAGE / 'aurora-stage2-commit').read_text()
        wait = script.index('bootchain_arch.py --wait-probe')
        self.assertLess(wait, script.index('exec /usr/bin/update-aura'))


@unittest.skipUnless(shutil.which('dtc') and shutil.which('fdtget'), 'requires dtc')
class ArchLayout(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.env = {'TARGET': '/esp/m1n1/boot.bin', 'M1N1': '/usr/lib/asahi-boot/m1n1.bin',
                    'U_BOOT': '/usr/lib/asahi-boot/u-boot-nodtb.bin'}
        self.put('/usr/lib/asahi-boot/m1n1.bin', b'AURA')
        self.put('/usr/lib/asahi-boot/u-boot-nodtb.bin', b'U-BOOT')
        self.target = self.put('/esp/m1n1/boot.bin', b'GOOD-STAGE2')
        self.backup = self.put('/esp/m1n1/boot.bin.old', b'OLDER-STAGE2')
        (self.root / 'boot').mkdir()

    def put(self, path, content):
        path = self.root / path.lstrip('/')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def dtb(self, board, cells):
        dts = f'''/dts-v1/; / {{ compatible = "apple,{board}", "apple,t8112";
                  dart {{ compatible = "apple,t8110-dart"; #iommu-cells = <{cells}>; }}; }};'''
        return subprocess.check_output(['dtc', '-q', '-I', 'dts', '-O', 'dtb'], input=dts.encode())

    def kernel(self, release, cells=1, board='j413', generation=1, pkgbase=None):
        """A kernel package as linux-aurora installs it, plus mkinitcpio's /boot copy."""
        self.put(f'/usr/lib/modules/{release}/vmlinuz', release.encode())
        if generation is not None:
            self.put(f'/usr/lib/modules/{release}/dtb-abi', f'{generation}\n'.encode())
        if pkgbase:
            self.put(f'/usr/lib/modules/{release}/pkgbase', f'{pkgbase}\n'.encode())
            self.put(f'/boot/vmlinuz-{pkgbase}', release.encode())
        return self.put(f'/usr/lib/modules/{release}/dtbs/t8112-{board}.dtb', self.dtb(board, cells))

    def apply(self):
        arch.ArchUpdate(self.root, self.env).apply()

    def unchanged(self):
        self.assertEqual(self.target.read_bytes(), b'GOOD-STAGE2')
        self.assertEqual(self.backup.read_bytes(), b'OLDER-STAGE2')
        self.assertFalse((self.root / 'boot/dtb').exists())

    def test_newest_kernel_trees_are_written_with_a_backup_and_no_boot_dtb(self):
        self.kernel('7.3.0-1-23-ARCH', pkgbase='linux-aurora-fallback')
        blob = self.kernel('7.3.0-1-24-ARCH', 5, pkgbase='linux-aurora').read_bytes()
        self.apply()
        payload = self.target.read_bytes()
        self.assertTrue(payload.startswith(b'AURA' + blob))
        self.assertEqual(self.backup.read_bytes(), b'GOOD-STAGE2')
        # GRUB boots with U-Boot's tree, so Arch keeps no /boot/dtb link.
        self.assertFalse((self.root / 'boot/dtb').exists())
        self.assertFalse(list((self.root / 'boot').glob('dtb-*')))
        self.apply()
        self.assertEqual(self.backup.read_bytes(), b'GOOD-STAGE2')
        self.assertEqual(self.target.read_bytes(), payload)

    def test_retained_older_generation_refuses_and_names_pacman(self):
        self.kernel('7.1.0-1-1-ARCH', generation=0, pkgbase='linux-aurora-old')
        self.kernel('7.2.0-1-1-ARCH', generation=1)
        self.kernel('7.3.0-1-1-ARCH', 5, generation=2, pkgbase='linux-aurora')
        with self.assertRaises(bootchain.Refused) as result:
            self.apply()
        message = str(result.exception)
        self.assertIn('DT ABI generation 2', message)
        self.assertIn('7.1.0-1-1-ARCH (generation 0), 7.2.0-1-1-ARCH (generation 1)', message)
        self.assertIn("`sudo pacman -R $(pacman -Qqo '/usr/lib/modules/7.1.0-1-1-ARCH/vmlinuz' "
                      "'/usr/lib/modules/7.2.0-1-1-ARCH/vmlinuz')`", message)
        self.assertIn('Stage 2 is kept', message)
        self.assertNotIn('dnf', message)
        self.assertNotIn('/boot/dtb', message)
        self.assertNotIn('\n', message)
        self.unchanged()

    def test_removing_the_older_kernel_lets_the_new_trees_through(self):
        self.kernel('7.1.0-1-1-ARCH', generation=0)
        new = self.kernel('7.3.0-1-1-ARCH', 5).read_bytes()
        with self.assertRaisesRegex(bootchain.Refused, 'generation 0'):
            self.apply()
        shutil.rmtree(self.root / 'usr/lib/modules/7.1.0-1-1-ARCH')
        self.apply()
        self.assertTrue(self.target.read_bytes().startswith(b'AURA' + new))

    def test_missing_marker_is_generation_one(self):
        self.kernel('7.1.0-1-1-ARCH', generation=None)
        self.kernel('7.3.0-1-1-ARCH')
        self.apply()
        self.assertTrue(self.target.read_bytes().startswith(b'AURA'))

    def test_missing_marker_still_refuses_a_later_generation(self):
        self.kernel('7.1.0-1-1-ARCH', generation=None)
        self.kernel('7.3.0-1-1-ARCH', generation=2)
        with self.assertRaisesRegex(bootchain.Refused, r'7.1.0-1-1-ARCH \(generation 1\)'):
            self.apply()
        self.unchanged()

    def test_invalid_marker_refuses(self):
        self.kernel('7.3.0-1-1-ARCH')
        self.put('/usr/lib/modules/7.3.0-1-1-ARCH/dtb-abi', b'one\n')
        with self.assertRaisesRegex(bootchain.Refused, 'invalid DT ABI generation'):
            self.apply()
        self.unchanged()

    def test_kernel_without_dtbs_refuses(self):
        self.kernel('7.3.0-1-1-ARCH')
        self.put('/usr/lib/modules/7.4.0-1-1-ARCH/vmlinuz', b'no trees')
        with self.assertRaisesRegex(bootchain.Refused, '7.4.0-1-1-ARCH has no DTB directory'):
            self.apply()
        self.unchanged()

    def test_fedora_dtb_directory_is_not_arch_layout(self):
        self.put('/usr/lib/modules/7.3.0-1-1-ARCH/vmlinuz', b'kernel')
        self.put('/usr/lib/modules/7.3.0-1-1-ARCH/dtb/apple/t8112-j413.dtb', self.dtb('j413', 1))
        with self.assertRaisesRegex(bootchain.Refused, 'no DTB directory'):
            self.apply()
        self.unchanged()

    def test_boot_image_without_its_package_is_not_ignored(self):
        self.kernel('7.3.0-1-1-ARCH', pkgbase='linux-aurora')
        self.put('/boot/vmlinuz-linux-gone', b'a kernel GRUB still offers')
        with self.assertRaisesRegex(bootchain.Refused, 'linux-gone has no DTB directory'):
            self.apply()
        self.unchanged()

    def test_every_kernel_without_dtbs_is_named_with_its_fix(self):
        # hardware-validation#129 F3: lab kernels left in /boot stopped the
        # run, and the refusal named one of them and no fix.
        self.kernel('7.3.0-1-1-ARCH', pkgbase='linux-aurora')
        self.put('/boot/initramfs-linux-aurora.img', b'the packaged kernel initramfs')
        self.put('/boot/vmlinuz-linux', b'a lab kernel')
        self.put('/boot/initramfs-linux.img', b'its initramfs')
        self.put('/boot/initramfs-linux-fallback.img', b'its fallback initramfs')
        self.put('/boot/vmlinuz-lab-7.2', b'another lab kernel')
        self.put('/usr/lib/modules/7.4.0-1-1-ARCH/vmlinuz', b'no trees')
        with self.assertRaises(bootchain.Refused) as refused:
            self.apply()
        self.unchanged()
        message = str(refused.exception).splitlines()
        self.assertEqual(message[:3], [
            'kernel 7.4.0-1-1-ARCH has no DTB directory (/usr/lib/modules/7.4.0-1-1-ARCH/dtbs is missing)',
            'kernel lab-7.2 has no DTB directory (/boot/vmlinuz-lab-7.2: no installed kernel package provides it)',
            'kernel linux has no DTB directory (/boot/vmlinuz-linux: no installed kernel package provides it)'])
        # The packaged kernel's own initramfs is never in the command.
        self.assertIn('`sudo mkdir -p /boot/stray-kernels && sudo mv /boot/vmlinuz-lab-7.2 /boot/vmlinuz-linux '
                      '/boot/initramfs-linux.img /boot/initramfs-linux-fallback.img /boot/stray-kernels/`, '
                      'then `sudo grub-mkconfig -o /boot/grub/grub.cfg`', message[4])
        self.assertEqual(message[5], '  7.4.0-1-1-ARCH: install its device trees in '
                         '/usr/lib/modules/7.4.0-1-1-ARCH/dtbs/, or remove the kernel '
                         '(`pacman -Qo /usr/lib/modules/7.4.0-1-1-ARCH/vmlinuz` names its package, '
                         '`sudo pacman -R <package>` removes it)')
        self.assertEqual(message[6], 'Then run `sudo update-aura` again. No kernel is removed automatically')
        self.assertEqual(len(message), 7)

    def test_moving_the_stray_kernel_away_clears_the_refusal(self):
        self.kernel('7.3.0-1-1-ARCH', pkgbase='linux-aurora')
        stray = self.put('/boot/vmlinuz-linux', b'a lab kernel')
        with self.assertRaisesRegex(bootchain.Refused, 'kernel linux has no DTB directory'):
            self.apply()
        (self.root / 'boot/stray-kernels').mkdir()
        stray.rename(self.root / 'boot/stray-kernels/vmlinuz-linux')
        self.apply()
        self.assertTrue(self.target.read_bytes().startswith(b'AURA'))

    def test_boot_image_of_an_installed_package_is_that_kernel(self):
        self.kernel('7.3.0-1-1-ARCH', pkgbase='linux-aurora')
        self.apply()
        self.assertTrue(self.target.read_bytes().startswith(b'AURA'))

    def test_no_kernel_preserves_stage2(self):
        with self.assertRaisesRegex(bootchain.Refused, 'no remaining installed kernels'):
            self.apply()
        self.unchanged()

    def test_unrelated_refusals_pass_through_unchanged(self):
        self.kernel('7.3.0-1-1-ARCH')
        self.put('/proc/device-tree/compatible', b'apple,j700\0')
        with self.assertRaisesRegex(bootchain.Refused, '^selected DTBs have no apple,j700$'):
            self.apply()
        self.unchanged()

    def test_failure_before_live_rename_keeps_live_stage2(self):
        self.kernel('7.3.0-1-1-ARCH')
        original = bootchain.os.replace
        def replace(source, destination):
            if destination == self.target:
                raise OSError('interrupted before commit')
            return original(source, destination)
        with patch.object(bootchain.os, 'replace', side_effect=replace):
            with self.assertRaises(OSError):
                self.apply()
        self.assertEqual(self.target.read_bytes(), b'GOOD-STAGE2')
        self.assertEqual(self.backup.read_bytes(), b'GOOD-STAGE2')
        self.assertFalse(list(self.target.parent.glob('.boot.bin.*')))

    def test_stage2_symlink_is_preserved(self):
        self.kernel('7.3.0-1-1-ARCH')
        self.target.unlink()
        self.target.symlink_to('boot.bin.old')
        with self.assertRaisesRegex(bootchain.Refused, 'target is a symlink'):
            self.apply()
        self.assertEqual(self.backup.read_bytes(), b'OLDER-STAGE2')


@unittest.skipUnless(shutil.which('dtc') and shutil.which('fdtget'), 'requires dtc')
class ArchTrial(unittest.TestCase):
    setUp = ArchLayout.setUp
    put = ArchLayout.put
    dtb = ArchLayout.dtb
    kernel = ArchLayout.kernel
    apply = ArchLayout.apply
    unchanged = ArchLayout.unchanged
    RELEASE = '7.3.0-1-24-ARCH'

    def trial_setup(self):
        self.env.update(ESP_ROOT='/esp', ESP_DEVICE='/dev/test-esp', ESP_FSTYPE='vfat')
        self.put('/proc/device-tree/compatible', b'apple,j413\0apple,t8112\0')
        self.put('/proc/device-tree/chosen/aura,stage1-version', b'1.0.0b8\0')
        self.kernel(self.RELEASE, pkgbase='linux-aurora')
        self.candidate = self.target.with_name('boot.bin.next')
        self.marker = self.root / 'esp/aura-try'
        self.prev = self.target.with_name('boot.bin.prev')
        self.attempts = self.root / 'var/lib/aurora-stage2/attempts'
        self.addCleanup(patch.stopall)
        patch.object(bootchain.Update, 'check_esp').start()
        self.flush = patch.object(bootchain.Update, 'flush_esp').start()

    def trial_boot(self):
        # aura Stage 1 marks the try spent before it loads the candidate.
        self.marker.write_bytes(b'spent\nm1n1/boot.bin.next\n')
        self.put('/proc/device-tree/chosen/aurora,trial', b'm1n1/boot.bin.next\0')

    def commit(self):
        arch.ArchUpdate(self.root, self.env).commit()

    def guard(self):
        arch.ArchUpdate(self.root, self.env).guard()

    def sane(self):
        self.put('/sys/kernel/debug/devices_deferred', b'')
        self.put('/proc/device-tree/soc/dcp/compatible', b'apple,t8112-dcp\0')
        platform = self.root / 'sys/bus/platform/devices/dcp'
        platform.mkdir(parents=True)
        (platform / 'of_node').symlink_to(self.root / 'proc/device-tree/soc/dcp')
        driver = self.root / 'sys/bus/platform/drivers/dcp'
        driver.mkdir(parents=True)
        (platform / 'driver').symlink_to(driver)
        original = bootchain.subprocess.check_output
        def output(command, **kwargs):
            if command[0] == 'findmnt':
                return '/dev/mapper/root[/root]\n'
            if command[0] == 'lsblk':
                return 'dm-0\nnvme0n1p6\nnvme0n1\n'
            return original(command, **kwargs)
        patch.object(bootchain.subprocess, 'check_output', side_effect=output).start()

    def test_arm_keeps_the_live_image(self):
        self.trial_setup()
        self.apply()
        self.assertEqual(self.marker.read_bytes(), b'armed\nm1n1/boot.bin.next\n')
        self.assertTrue(self.candidate.read_bytes().startswith(b'AURA'))
        self.assertEqual(self.target.read_bytes(), b'GOOD-STAGE2')
        self.assertEqual(self.backup.read_bytes(), b'OLDER-STAGE2')
        self.assertFalse(self.prev.exists())
        self.assertTrue((self.attempts / hashlib.sha256(self.candidate.read_bytes()).hexdigest()).exists())
        self.commit()  # Still on the ordinary boot that armed it.
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.target.read_bytes(), b'GOOD-STAGE2')

    def test_trial_boot_commits(self):
        self.trial_setup()
        self.apply()
        payload = self.candidate.read_bytes()
        self.trial_boot()
        self.sane()
        self.commit()
        self.assertEqual(self.target.read_bytes(), payload)
        self.assertEqual(self.prev.read_bytes(), b'GOOD-STAGE2')
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.candidate.exists())
        self.apply()  # The pacman hook on the same boot does not rearm.
        self.assertFalse(self.marker.exists())
        with patch.object(bootchain.subprocess, 'run') as command:
            self.guard()
        command.assert_not_called()

    def test_fallback_keeps_the_live_image_and_never_rearms_this_kernel(self):
        self.trial_setup()
        self.apply()
        payload = self.candidate.read_bytes()
        # aura spent the try, the candidate failed, the configured image booted.
        self.marker.write_bytes(b'spent\nm1n1/boot.bin.next\n')
        with patch('builtins.print') as log:
            self.commit()
        self.assertIn('previous Stage 2 verified on disk', log.call_args[0][0])
        self.assertIn('sudo update-aura --retry', log.call_args[0][0])
        self.assertEqual(self.target.read_bytes(), b'GOOD-STAGE2')
        self.assertEqual(self.candidate.read_bytes(), payload)
        with patch('builtins.print') as log:
            self.apply()
        self.assertIn('sudo update-aura --retry', log.call_args_list[0][0][0])
        self.assertTrue(self.marker.read_bytes().startswith(b'spent\n'))
        self.assertEqual(self.target.read_bytes(), b'GOOD-STAGE2')

    def test_retry_rearms_spent_trial_and_commits_on_next_boot(self):
        self.trial_setup()
        self.apply()
        payload = self.candidate.read_bytes()
        # Trial was spent (e.g. powered off at the LUKS prompt) and booted back into live Stage 2.
        self.marker.write_bytes(b'spent\nm1n1/boot.bin.next\n')
        with patch('builtins.print'):
            self.commit()
        with patch('builtins.print') as log:
            arch.ArchUpdate(self.root, self.env).retry_trial()
        self.assertIn('rearmed', log.call_args[0][0])
        self.assertEqual(self.marker.read_bytes(), b'armed\nm1n1/boot.bin.next\n')
        self.assertEqual(self.target.read_bytes(), b'GOOD-STAGE2')
        self.trial_boot()
        self.sane()
        self.commit()
        self.assertEqual(self.target.read_bytes(), payload)
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.candidate.exists())

    def test_aura_update_on_the_same_kernel_trials_after_a_commit(self):
        self.trial_setup()
        self.apply()
        self.trial_boot()
        self.sane()
        self.commit()
        committed = self.target.read_bytes()
        # Same boot, same kernel release: the new aura still gets its trial.
        self.put('/usr/lib/asahi-boot/m1n1.bin', b'AURA-2')
        self.apply()
        self.assertEqual(self.marker.read_bytes(), b'armed\nm1n1/boot.bin.next\n')
        self.assertTrue(self.candidate.read_bytes().startswith(b'AURA-2'))
        self.assertEqual(self.target.read_bytes(), committed)
        with patch.object(bootchain.subprocess, 'run') as command:
            self.guard()
        command.assert_not_called()

    def test_guard_reboots_an_uncommitted_trial(self):
        self.trial_setup()
        self.apply()
        self.trial_boot()
        with patch.object(bootchain.subprocess, 'run') as command:
            self.guard()
        command.assert_called_once_with(['systemctl', '--no-block', 'reboot'], check=True)
        self.assertEqual(self.target.read_bytes(), b'GOOD-STAGE2')

    def test_failed_boot_checks_refuse_the_commit(self):
        self.trial_setup()
        self.apply()
        self.trial_boot()
        self.sane()
        self.put('/sys/kernel/debug/devices_deferred', b'dcp\tplatform: waiting for supplier\n')
        with self.assertRaisesRegex(bootchain.Refused, 'DT device still deferred'):
            self.commit()
        self.assertEqual(self.target.read_bytes(), b'GOOD-STAGE2')
        self.assertTrue(self.marker.exists())

    def test_abi_refusal_precedes_every_esp_write(self):
        self.trial_setup()
        self.kernel('7.1.0-1-1-ARCH', generation=0)
        with self.assertRaisesRegex(bootchain.Refused, 'pacman -R'):
            self.apply()
        self.unchanged()
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.candidate.exists())
        self.assertFalse(self.attempts.exists())

    def test_kernel_installed_after_arming_cannot_bypass_the_abi_guard(self):
        self.trial_setup()
        self.apply()
        self.trial_boot()
        self.sane()
        self.kernel('7.1.0-1-1-ARCH', generation=0)
        with self.assertRaisesRegex(bootchain.Refused, 'retained kernels now require an older'):
            self.commit()
        self.assertEqual(self.target.read_bytes(), b'GOOD-STAGE2')
        self.assertFalse(self.prev.exists())

    def test_stage1_without_aura_try_replaces_directly(self):
        self.trial_setup()
        self.put('/proc/device-tree/chosen/aura,stage1-version', b'1.0.0b3\0')
        self.apply()
        self.assertTrue(self.target.read_bytes().startswith(b'AURA'))
        self.assertEqual(self.backup.read_bytes(), b'GOOD-STAGE2')
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.candidate.exists())

    def test_ctxr_trial_and_commit_touch_only_the_ctxr_slot(self):
        self.trial_setup()
        self.put('/proc/device-tree/chosen/aura,stage1-version', b'1.0.0b23\0')
        self.put('/usr/share/aura/monitor-free', b'')
        self.put('/proc/device-tree/compatible', b'apple,j700\0apple,t8140\0')
        self.kernel(self.RELEASE, board='j700', pkgbase='linux-aurora')
        ctxr = self.put('/esp/m1n1/boot-ctxr.bin', b'GOOD-CTXR')
        self.loaded(b'GOOD-CTXR')
        candidate = ctxr.with_name('boot-ctxr.bin.next')
        self.apply()
        self.assertEqual(self.marker.read_bytes(), b'armed\nm1n1/boot-ctxr.bin.next\n')
        self.assertNotIn(self.dtb('j413', 1), candidate.read_bytes())
        payload = candidate.read_bytes()
        self.marker.write_bytes(b'spent\nm1n1/boot-ctxr.bin.next\n')
        self.put('/proc/device-tree/chosen/aurora,trial', b'm1n1/boot-ctxr.bin.next\0')
        self.put('/proc/sys/kernel/osrelease', f'{self.RELEASE}\n'.encode())
        self.put('/proc/device-tree/chosen/aurora,boot-security/measurement@1/stage', b'stage2\0')
        self.put('/proc/device-tree/chosen/aurora,boot-security/measurement@1/component', b'dtb\0')
        self.put('/proc/device-tree/chosen/aurora,boot-security/measurement@1/sha256',
                 hashlib.sha256(self.dtb('j700', 1)).digest())
        self.sane()
        # Stale Stage 1 measurement (old GOOD-CTXR) must refuse before touching ESP.
        with self.assertRaisesRegex(bootchain.Refused, 'measurement'):
            self.commit()
        self.assertEqual(ctxr.read_bytes(), b'GOOD-CTXR')
        # Matching Stage 1 measurement commits cleanly.
        self.loaded(payload)
        self.commit()
        self.assertEqual(ctxr.read_bytes(), payload)
        self.assertEqual(self.target.read_bytes(), b'GOOD-STAGE2')
        self.assertFalse(self.marker.exists())

    def esp(self):
        esp = self.root / 'esp'
        return {p.relative_to(esp).as_posix(): p.read_bytes() for p in sorted(esp.rglob('*')) if p.is_file()}

    def loaded(self, data):
        """This boot's record of the image Stage 1 loaded (aura 1.0.0b12 on, secboot.c)."""
        node = '/proc/device-tree/chosen/aurora,boot-security/measurement@0'
        for name, value in (('stage', 'stage1'), ('component', 'next-stage')):
            self.put(f'{node}/{name}', value.encode() + b'\0')
        self.put(f'{node}/sha256', hashlib.sha256(data).digest())

    def test_stage1_loading_another_file_gets_no_trial(self):
        # fedora-aurora#452 on Arch's layout: Stage 1 loads aura/stage2.bin, not boot.bin.
        self.trial_setup()
        self.put('/proc/device-tree/chosen/aura,stage1-version', b'1.0.0b13\0')
        self.loaded(self.put('/esp/aura/stage2.bin', b'LAB-STAGE2').read_bytes())
        before = self.esp()
        with patch('builtins.print') as log:
            self.apply()
        self.assertEqual(self.esp(), before)
        self.assertFalse(self.attempts.exists() and list(self.attempts.iterdir()))
        text = ' '.join(str(call.args[0]) for call in log.call_args_list)
        self.assertIn('Stage 1 loads aura/stage2.bin, not m1n1/boot.bin: not touching the boot chain', text)
        self.assertIn('Stage 2 left unchanged', text)
        # The same boot with Stage 1 loading boot.bin arms the trial.
        self.loaded(self.target.read_bytes())
        self.apply()
        self.assertEqual(self.marker.read_bytes(), b'armed\nm1n1/boot.bin.next\n')

    def test_stale_trial_is_withdrawn_once_the_live_image_matches(self):
        # bootchain.Update.apply() withdraws a trial this updater armed when the
        # target already holds the payload; ArchUpdate.apply() must do the same.
        self.trial_setup()
        self.apply()
        self.assertEqual(self.marker.read_bytes(), b'armed\nm1n1/boot.bin.next\n')
        self.target.write_bytes(self.candidate.read_bytes())
        with patch('builtins.print'):
            self.apply()
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.candidate.exists())

    def test_direct_replacement_needs_the_same_proof_and_no_downgrade(self):
        self.trial_setup()
        self.put('/proc/device-tree/chosen/aura,stage1-version', b'1.0.0b3\0')  # No aura-try.
        self.put('/usr/lib/asahi-boot/m1n1.bin', b'AURA##aura_ver##1.0.0b12\0')
        self.put('/proc/device-tree/chosen/asahi,m1n1-stage2-version', b'1.0.0b13\0')
        with patch('builtins.print'):
            self.apply()
        self.unchanged()
        self.env['AURORA_STAGE2_ALLOW_DOWNGRADE'] = '1'
        self.apply()
        self.assertTrue(self.target.read_bytes().startswith(b'AURA##aura_ver##1.0.0b12\0'))
        self.assertEqual(self.backup.read_bytes(), b'GOOD-STAGE2')


    def test_uboot_is_ordered_by_source_on_both_paths(self):
        # ALARM's live 870bd781 (built Dec 15 23:46) and 1a09488a (committed
        # 13:34, built 16:25): by source 1a09488a is the newer one.
        live = b'UBOOT\0U-Boot 2026.07-g870bd78147dd (Dec 15 2026 - 23:46:00 +0000)\0'
        newer = b'UBOOT\0U-Boot 2026.07-aurora-src.20261215133403-g1a09488a581d (Dec 15 2026 - 13:34:03 +0000)\0'
        older = b'UBOOT\0U-Boot 2026.07-aurora-src.20261213213319-g6b1f3670f231 (Dec 13 2026 - 21:33:19 +0000)\0'
        for stage1, packaged, armed in (('1.0.0b8', newer, True), ('1.0.0b8', older, False),
                                        ('1.0.0b3', newer, True), ('1.0.0b3', older, False)):
            with self.subTest(stage1=stage1, packaged=packaged):
                self.setUp()
                self.trial_setup()
                self.put('/proc/device-tree/chosen/aura,stage1-version', f'{stage1}\0'.encode())
                tree = bootchain.FDT_MAGIC + (40).to_bytes(4, 'big') + bytes(32)
                composed = b'AURA' + tree + gzip.compress(live, mtime=0) + b'display=120\n'
                self.target.write_bytes(composed)
                self.put('/usr/lib/asahi-boot/u-boot-nodtb.bin', packaged)
                with patch('builtins.print'):
                    self.apply()
                if stage1 == '1.0.0b8':
                    self.assertEqual(self.marker.exists(), armed)
                    self.assertEqual(self.target.read_bytes(), composed)
                else:
                    self.assertEqual(self.target.read_bytes() != composed, armed)

if __name__ == '__main__':
    unittest.main()
