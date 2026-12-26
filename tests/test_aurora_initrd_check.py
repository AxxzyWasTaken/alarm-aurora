"""Unit tests for aurora-initrd-check (kernel/initrd module match check)."""

from __future__ import annotations

import gzip
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "packages/aurora-boot/aurora-initrd-check"


def _make_cpio_newc(entries: list[tuple[str, bytes]]) -> bytes:
    out = bytearray()
    ino = 1
    for name, data in entries:
        nb = name.encode("utf-8") + b"\x00"
        hdr = (
            b"070701"
            + f"{ino:08x}".encode()
            + f"{0o100644:08x}".encode()
            + b"00000000" * 2
            + f"{1:08x}".encode()
            + b"00000000"
            + f"{len(data):08x}".encode()
            + b"00000000" * 4
            + f"{len(nb):08x}".encode()
            + b"00000000"
        )
        ino += 1
        out.extend(hdr)
        out.extend(nb)
        while len(out) % 4:
            out.append(0)
        out.extend(data)
        while len(out) % 4:
            out.append(0)
    trailer = b"TRAILER!!!\x00"
    hdr = (
        b"070701"
        + b"00000000" * 11
        + f"{len(trailer):08x}".encode()
        + b"00000000"
    )
    out.extend(hdr)
    out.extend(trailer)
    while len(out) % 4:
        out.append(0)
    return bytes(out)


class AuroraInitrdCheckTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name)
        self.kver = "7.3.0-11-aurora"
        self.mods = self.base / "modules" / self.kver / "kernel/drivers"
        self.mods.mkdir(parents=True)
        self.nvme_good = b"FAKE_NVME_KO_BUILD_41"
        self.kbd_good = b"FAKE_KBD_KO_BUILD_41"
        self.nvme_old = b"FAKE_NVME_KO_BUILD_35"
        (self.mods / "nvme-apple.ko").write_bytes(self.nvme_good)
        (self.mods / "dockchannel-hid.ko").write_bytes(self.kbd_good)
        self.vmlinuz = self.base / "vmlinuz"
        self.vmlinuz.write_bytes(b"FAKE_VMLINUZ_PREFIX" + bytes.fromhex("aabbccddeeff00112233445566778899aabbccdd") + b"END")
        self.initrd = self.base / "initrd.img"

    def tearDown(self):
        self.td.cleanup()

    def _write_initrd(self, nvme: bytes | None, kbd: bytes | None):
        entries = []
        if nvme is not None:
            entries.append((f"usr/lib/modules/{self.kver}/kernel/drivers/nvme-apple.ko", nvme))
        if kbd is not None:
            entries.append((f"usr/lib/modules/{self.kver}/kernel/drivers/dockchannel-hid.ko", kbd))
        self.initrd.write_bytes(gzip.compress(_make_cpio_newc(entries)))

    def _run(self, *extra: str, env_override: dict[str, str] | None = None):
        env = os.environ.copy()
        if env_override:
            env.update(env_override)
        return subprocess.run(
            [sys.executable, str(SCRIPT), self.kver, str(self.vmlinuz), str(self.initrd),
             "--modules-dir", str(self.base / "modules" / self.kver), *extra],
            capture_output=True,
            text=True,
            env=env,
        )

    def test_matching_modules_pass(self):
        self._write_initrd(self.nvme_good, self.kbd_good)
        res = self._run()
        self.assertEqual(res.returncode, 0, res.stderr)

    def test_stale_module_detected_and_rebuilt_once(self):
        self._write_initrd(self.nvme_old, self.kbd_good)
        # Rebuild helper fixes the initrd to match on-disk modules.
        rebuilder = self.base / "rebuild.py"
        good_blob = gzip.compress(_make_cpio_newc([
            (f"usr/lib/modules/{self.kver}/kernel/drivers/nvme-apple.ko", self.nvme_good),
            (f"usr/lib/modules/{self.kver}/kernel/drivers/dockchannel-hid.ko", self.kbd_good),
        ]))
        good_path = self.base / "good.img"
        good_path.write_bytes(good_blob)
        rebuilder.write_text(
            f"#!/usr/bin/env python3\nimport shutil\nshutil.copyfile({str(good_path)!r}, {str(self.initrd)!r})\n"
        )
        rebuilder.chmod(0o755)
        res = self._run("--rebuild", sys.executable, str(rebuilder))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("does not match", res.stderr)
        self.assertIn("rebuilt", res.stderr)

    def test_missing_keyboard_module_fails(self):
        self._write_initrd(self.nvme_good, None)
        res = self._run()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("missing dockchannel-hid", res.stderr)

    def test_sig_key_mismatch_against_vmlinuz_fails(self):
        self._write_initrd(self.nvme_good, self.kbd_good)
        # Provide a fake modinfo that returns a sig_key absent from vmlinuz.
        fake_bin = self.base / "bin"
        fake_bin.mkdir()
        modinfo = fake_bin / "modinfo"
        modinfo.write_text(
            "#!/bin/sh\n"
            "if [ \"$2\" = sig_key ]; then echo '11:22:33:44:55:66:77:88:99:00:11:22:33:44:55:66:77:88:99:00'; fi\n"
            "if [ \"$2\" = vermagic ]; then echo '7.3.0-11-aurora SMP preempt mod_unload aarch64'; fi\n"
        )
        modinfo.chmod(0o755)
        res = self._run(env_override={"PATH": f"{fake_bin}:{os.environ.get('PATH', '')}"})
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("sig_key", res.stderr)


class CheckAllTests(unittest.TestCase):
    """Which kernels aurora-initrd-check-all hands to the checker."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        for path in ("boot/vmlinuz-linux-aurora", "boot/initramfs-linux-aurora.img",
                     "etc/mkinitcpio.d/linux-aurora.preset"):
            self._write(path, "x")
        self.checker = self._script("checker", f'echo "$1" >>"{self.root}/checked"')

    def _write(self, path, text):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def _script(self, path, body):
        p = self._write(path, f"#!/bin/sh\n{body}\n")
        p.chmod(0o755)
        return p

    def _checked(self, releases, owned):
        for release in releases:
            self._write(f"usr/lib/modules/{release}/pkgbase", "linux-aurora\n")
        cases = "".join(f"*/{r}/pkgbase) exit 0 ;; " for r in owned)
        self._script("bin/pacman", f'case $2 in {cases}*) exit 1 ;; esac')
        env = {**os.environ, "PATH": f"{self.root}/bin:{os.environ['PATH']}",
               "AURORA_INITRD_CHECK": str(self.checker), "AURORA_INITRD_CHECK_ROOT": str(self.root)}
        res = subprocess.run(["bash", str(SCRIPT.with_name("aurora-initrd-check-all"))],
                             capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 0, res.stderr)
        log = self.root / "checked"
        return log.read_text().split() if log.exists() else []

    def test_replaced_kernel_put_back_by_kernel_modules_hook_is_skipped(self):
        new, old = "7.3.0-1-100-ARCH", "7.3.0-1-97-ARCH"
        self.assertEqual(self._checked([new, old], owned=[new]), [new])

    def test_installed_kernel_is_checked(self):
        self.assertEqual(self._checked(["7.3.0-1-100-ARCH"], owned=["7.3.0-1-100-ARCH"]), ["7.3.0-1-100-ARCH"])

    def test_every_kernel_is_checked_when_pacman_names_no_owner(self):
        releases = ["7.3.0-1-100-ARCH", "7.3.0-1-97-ARCH"]
        self.assertEqual(self._checked(releases, owned=[]), releases)


if __name__ == "__main__":
    unittest.main()
