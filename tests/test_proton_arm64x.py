# SPDX-License-Identifier: MIT
import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest
from unittest import mock

PACKAGE = Path(__file__).resolve().parents[1] / 'packages/aurora-proton'
spec = importlib.util.spec_from_file_location('arm64x', PACKAGE / 'arm64x.py')
arm64x = importlib.util.module_from_spec(spec)
spec.loader.exec_module(arm64x)

OPT = 0x98
DIRS = OPT + 112
TEXT = OPT + 240
SLOT = 0x400
RVA = 0x1000


def fixture(target=0x2500, pad=0xcc):
    """Two sections. Only the relocated view has exports and a usable IAT."""
    data = bytearray(0x1800)

    def put(at, fmt, *args):
        struct.pack_into('<' + fmt, data, at, *args)

    put(0, '2s', b'MZ')
    put(0x3c, 'I', OPT - 24)
    put(OPT - 24, '4sHH12xH', b'PE', 0xaa64, 2, 240)
    put(OPT, 'H', 0x20b)
    put(OPT + 24, 'QI', 0x180000000, 0x1000)
    put(OPT + 60, 'I', 0x400)
    put(OPT + 108, 'I', 16)
    put(DIRS + 80, 'II', 0x2000, 0x100)
    put(DIRS + 96, 'II', 0x24fc, 8)
    put(DIRS + 104, 'II', 0x2600, 64)
    put(TEXT, '8sIIII', b'.text', 6, RVA, 0x400, SLOT)
    put(TEXT + 40, '8sIIII', b'.rdata', 0x1000, 0x2000, 0x1000, 0x800)
    put(SLOT, '2si10B', b'\xff\x25', target - RVA - 6, *([pad] * 10))
    put(0x800, 'I', 0x100)
    put(0x8c8, 'Q', 0x180002100)
    put(0x8e0, 'IH', 0x800, 2)
    put(0x904, 'II', 0x2200, 1)
    put(0xa00, 'II', RVA | 2, 16)
    put(0xb14, 'III', 2, 0, 0x2400)
    put(0xc00, 'II', RVA, RVA)  # Two ordinals alias one slot.
    put(0xe04, 'IIII', 0x26a0, 0, 0x2710, 0x2680)
    put(0xe80, 'QQ', 0x26b0, 123)
    # VALUE (8 bytes), positive DELTA x4, negative DELTA x8, ZEROFILL.
    headers = struct.pack('<IIHIIHHH', 0, 24, 0xd000 | DIRS, 0x2300, 0x80,
                          0x2000 | (DIRS + 96), 1, 0)
    delay = struct.pack('<IIHHHH', 0x2000, 16, 0xe60c, 2, 0xc688, 0)
    put(0x1000, 'IIQI', 1, 12 + len(headers + delay), 6, len(headers + delay))
    data[0x1014:0x1014 + len(headers + delay)] = headers + delay
    return bytes(data)


class ImportThunks(unittest.TestCase):
    def test_relocated_normal_and_delay_imports_preserve_targets_and_padding(self):
        for target, pad in ((0x2500, 0), (0x2700, 0xcc)):
            with self.subTest(target=target):
                data = fixture(target, pad)
                patched, targets = arm64x.rewrite(data)
                self.assertEqual(targets, {RVA: target})
                expected = bytearray(data)
                struct.pack_into('<I', expected, TEXT + 8, 14)
                expected[SLOT:SLOT + 14] = bytes.fromhex('488da42400000000ff25') + struct.pack(
                    '<i', target - RVA - 14)
                self.assertEqual(patched, expected)
                self.assertEqual(arm64x.rewrite(patched), (patched, {}))

    def test_non_imports_unaligned_slots_and_delay_terminator_are_untouched(self):
        for target in (0x24f8, 0x2501, 0x2508, 0x2708, 0x2710):
            data = fixture(target)
            self.assertEqual(arm64x.rewrite(data), (data, {}))

    def test_reject_unsafe_exports_and_malformed_metadata(self):
        for label, at, fmt, value in (
                ('machine', OPT - 20, 'H', 0x8664), ('magic', OPT, 'H', 0x10b),
                ('mixed padding', SLOT + 15, 'B', 0), ('opcode', SLOT, 'B', 0xe9),
                ('native code', 0xa00, 'I', RVA), ('short code range', 0xa04, 'I', 15),
                ('unaligned export', 0xc00, 'Q', (RVA + 1) * 0x100000001),
                ('wrong section', TEXT, 'B', 0),
                ('short raw data', TEXT + 16, 'I', 14), ('short jump', TEXT + 8, 'I', 5),
                ('zero alignment', OPT + 32, 'I', 0), ('cross alignment', OPT + 32, 'I', 8),
                ('unknown DVRT', 0x1000, 'I', 2), ('truncated DVRT', 0x1004, 'I', 15),
                ('oversized block', 0x1018, 'I', 256), ('short VALUE', 0x1018, 'I', 12),
                ('unknown fixup', 0x101c, 'H', 0x3001), ('bad section index', 0x8e4, 'H', 3)):
            with self.subTest(label=label):
                data = bytearray(fixture())
                struct.pack_into('<' + fmt, data, at, value)
                self.assertEqual(arm64x.rewrite(bytes(data)), (data, {}))
        data = fixture(pad=0x90)
        self.assertEqual(arm64x.rewrite(data), (data, {}))

    def test_forwarder_inside_export_directory_is_not_code(self):
        data = bytearray(fixture())
        # Move the export directory to .text and put the candidate at its end.
        struct.pack_into('<I', data, 0x101e, RVA)
        data[SLOT + 0x40:SLOT + 0x50] = fixture(0x24c0)[SLOT:SLOT + 16]
        data[SLOT:SLOT + 40] = data[0xb00:0xb28]
        struct.pack_into('<I', data, TEXT + 8, 0x50)
        struct.pack_into('<I', data, 0xa04, 0x50)
        struct.pack_into('<II', data, 0xc00, RVA + 0x40, 0)
        self.assertEqual(arm64x.rewrite(bytes(data)), (data, {}))
        struct.pack_into('<I', data, 0x1022, 40)
        self.assertEqual(arm64x.rewrite(bytes(data))[1], {RVA + 0x40: 0x2500})

    def test_existing_virtual_size_never_shrinks(self):
        data = bytearray(fixture())
        struct.pack_into('<I', data, TEXT + 8, 100)
        patched, targets = arm64x.rewrite(bytes(data))
        self.assertTrue(targets)
        self.assertEqual(arm64x.u32(patched, TEXT + 8), 100)

    def test_inventory_and_atomic_install(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = root / 'test.dll'
        path.write_bytes(fixture())
        with self.assertRaisesRegex(ValueError, 'inventory'):
            arm64x.inventory(root)
        with mock.patch.object(arm64x, 'GE_COUNTS', (1, 1)):
            files = arm64x.inventory(root)
            self.assertEqual(path.read_bytes(), fixture())
            with self.assertRaisesRegex(ValueError, 'manifest'):
                arm64x.install(root, {'test.dll': {'thunks': 1, 'sha256': '0' * 64}})
            with mock.patch.object(Path, 'replace', side_effect=OSError('interrupted')):
                with self.assertRaises(OSError):
                    arm64x.install(root, files)
            self.assertEqual(path.read_bytes(), fixture())
            self.assertEqual(list(root.iterdir()), [path])
            arm64x.install(root, files)
            self.assertEqual(path.read_bytes(), arm64x.rewrite(fixture())[0])
            inode = path.stat().st_ino
            arm64x.install(root, files)
            self.assertEqual(path.stat().st_ino, inode)
