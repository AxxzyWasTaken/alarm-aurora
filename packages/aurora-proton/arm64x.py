# SPDX-License-Identifier: MIT
"""Give GE's ARM64X -import exports the x86-64 Wine hotpatch prologue.

See Wine bug 48938, TimmyTurner51/fh6-wine-fex and DroidDeck-Proton's
winebuild-arm64x-import-thunk-hotpatch.patch. Only the staged copy changes.
"""
import hashlib
from pathlib import Path
import re
import stat
import struct
import tempfile
from typing import NamedTuple

HOTPATCH = bytes.fromhex('48 8d a4 24 00 00 00 00')
JUMP = b'\xff\x25'
GE_COUNTS = (31, 2334)  # DLLs, unique import thunks in GE-Proton11-9-aarch64
EXPORT, LOAD_CONFIG, IAT, DELAY_IMPORT = 0, 10, 12, 13


def u32(data, offset):
    return struct.unpack_from('<I', data, offset)[0]


class Section(NamedTuple):
    header: int
    name: bytes
    size: int
    rva: int
    raw_size: int
    raw: int


def relocate(view, offset, records):
    """Apply DVRT v1 ARM64X records to a private x64 view, never to disk."""
    pos = 0
    while pos < len(records):
        symbol, length = struct.unpack_from('<QI', records, pos)
        pos += 12
        end = pos + length
        if end > len(records):
            raise ValueError('truncated dynamic relocation')
        if symbol != 6:  # IMAGE_DYNAMIC_RELOCATION_ARM64X
            pos = end
            continue
        while pos < end:
            page, size = struct.unpack_from('<II', records, pos)
            limit = pos + size
            if size <= 8 or limit > end or page & 0xfff:
                raise ValueError('invalid ARM64X relocation block')
            pos += 8
            while pos < limit:
                entry, = struct.unpack_from('<H', records, pos)
                pos += 2
                if not entry:
                    continue
                rva = page + (entry & 0xfff)
                kind = (entry >> 12) & 3
                width = 1 << (entry >> 14)
                if kind == 0:  # ZEROFILL
                    value = bytes(width)
                elif kind == 1:  # VALUE
                    value = records[pos:pos + width]
                    pos += width
                elif kind == 2:  # DELTA uses sign and scale in the width bits
                    delta, = struct.unpack_from('<H', records, pos)
                    pos += 2
                    delta *= 8 if entry & 0x8000 else 4
                    old = u32(view, offset(rva, 4))
                    value = struct.pack('<I', (old - delta if entry & 0x4000 else old + delta) & 0xffffffff)
                else:
                    raise ValueError('unknown ARM64X relocation')
                if pos > limit:
                    raise ValueError('truncated ARM64X fixup')
                at = offset(rva, len(value))
                view[at:at + len(value)] = value
            if pos != limit:
                raise ValueError('misaligned ARM64X fixup')


class Image:
    """Use native section headers and CHPE ranges to address a relocated x64 view."""

    def __init__(self, data):
        nt = u32(data, 0x3c)
        if data[:2] != b'MZ' or data[nt:nt + 6] != b'PE\0\0\x64\xaa':
            raise ValueError('not ARM64')
        opt = nt + 24
        count, = struct.unpack_from('<H', data, nt + 6)
        size, = struct.unpack_from('<H', data, nt + 20)
        self.dirs = opt + 112
        self.headers = u32(data, opt + 60)
        self.align = u32(data, opt + 32)
        if (data[opt:opt + 2] != b'\x0b\x02' or size < 112 + 14 * 8 or u32(data, opt + 108) < 14
                or not opt + size + count * 40 <= self.headers <= len(data)):
            raise ValueError('invalid PE32+ headers')
        self.sections = [Section(at, *struct.unpack_from('<8sIIII', data, at))
                         for at in range(opt + size, opt + size + count * 40, 40)]
        self.view = bytearray(data)
        config, length = self.directory(LOAD_CONFIG)
        if not config or length < 0xe8:
            raise ValueError('missing load configuration')
        load = self.offset(config, length)
        base, = struct.unpack_from('<Q', data, opt + 24)
        chpe, = struct.unpack_from('<Q', data, load + 0xc8)
        dvrt, index = struct.unpack_from('<IH', data, load + 0xe0)
        if not 0xe8 <= u32(data, load) <= length or chpe <= base or not 1 <= index <= count:
            raise ValueError('missing ARM64X metadata')
        table, entries = struct.unpack_from('<II', data, self.offset(chpe - base, 12) + 4)
        start = self.offset(table, entries * 8)
        self.amd64 = [(rva & ~3, length) for rva, length in
                      struct.iter_unpack('<II', data[start:start + entries * 8]) if rva & 3 == 2]
        reloc = self.sections[index - 1]
        version, length = struct.unpack_from('<II', data, self.offset(reloc.rva + dvrt, 8))
        if version != 1 or dvrt + 8 + length > reloc.raw_size:
            raise ValueError('invalid DVRT')
        at = self.offset(reloc.rva + dvrt, 8 + length) + 8
        relocate(self.view, self.offset, data[at:at + length])

    def offset(self, rva, size):
        """Translate a complete file-backed span, including raw .text padding."""
        if 0 <= rva and rva + size <= self.headers:
            return rva
        for section in self.sections:
            delta = rva - section.rva
            if (0 <= delta and delta + size <= section.raw_size and section.raw >= self.headers
                    and section.raw + delta + size <= len(self.view)):
                return section.raw + delta
        raise ValueError(f'unmapped RVA {rva:#x}')

    def directory(self, index):
        return struct.unpack_from('<II', self.view, self.dirs + index * 8)

    def imports(self):
        iat, size = self.directory(IAT)
        if iat and size:
            self.offset(iat, size)
            yield iat, iat + size
        delay, size = self.directory(DELAY_IMPORT)
        if not delay:
            return
        for desc in range(delay, delay + size - 31, 32):
            name, _, table, names = struct.unpack_from('<IIII', self.view, self.offset(desc, 32) + 4)
            if not name and not table:
                break
            if not table or table % 8 or not names:
                raise ValueError('invalid delay imports')
            length = 0
            while struct.unpack_from('<Q', self.view, self.offset(names + length, 8))[0]:
                length += 8
            self.offset(table, length)
            yield table, table + length

    def exports(self):
        export, size = self.directory(EXPORT)
        if not export or size < 40:
            return
        at = self.offset(export, 40)
        count, _, functions = struct.unpack_from('<III', self.view, at + 20)
        base = self.offset(functions, count * 4)
        for (rva,) in struct.iter_unpack('<I', self.view[base:base + count * 4]):
            if rva and rva % 16 == 0 and not export <= rva < export + size:
                if any(start <= rva and rva + 16 <= start + length for start, length in self.amd64):
                    yield rva


def rewrite(data):
    """Return new bytes and {export RVA: IAT RVA}. Reject malformed images as a whole."""
    try:
        pe = Image(data)
        imports = list(pe.imports())
        text, = (s for s in pe.sections if s.name.rstrip(b'\0') == b'.text')
        size = text.size
        result = bytearray(data)
        targets = {}
        for rva in sorted(set(pe.exports())):
            delta = rva - text.rva
            if delta < 0 or delta + 16 > text.raw_size or delta + 6 > text.size:
                continue
            at = pe.offset(rva, 16)
            code = data[at:at + 16]
            if (at != text.raw + delta or code[:2] != JUMP or code[6:] not in (bytes(10), b'\xcc' * 10)
                    or code != pe.view[at:at + 16]):
                continue
            rel, = struct.unpack_from('<i', code, 2)
            target = rva + 6 + rel
            if target % 8 or not any(lo <= target and target + 8 <= hi for lo, hi in imports):
                continue
            # Cover both instructions so stripping cannot truncate the new jump.
            end = delta + 14
            if end > size:
                if (not pe.align or pe.align & (pe.align - 1)
                        or end > ((text.size + pe.align - 1) & -pe.align)):
                    continue
                size = end
            result[at:at + 14] = HOTPATCH + JUMP + struct.pack('<i', rel - 8)
            targets[rva] = target
        if targets:
            struct.pack_into('<I', result, text.header + 8, size)
            return bytes(result), targets
    except (ValueError, struct.error):
        pass  # Non-hybrid or malformed DLL. The pinned inventory must still match.
    return data, {}


def check_counts(files):
    if not isinstance(files, dict) or any(
            not re.fullmatch(r'[a-zA-Z0-9_.-]+\.dll', name) or not isinstance(record, dict)
            or not isinstance(record.get('thunks'), int) or record['thunks'] <= 0
            or not isinstance(record.get('sha256'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', record['sha256'])
            for name, record in files.items()):
        raise ValueError('invalid ARM64X manifest')
    counts = len(files), sum(record['thunks'] for record in files.values())
    if counts != GE_COUNTS or 'ntdll.dll' in files:
        raise ValueError(f'unexpected GE ARM64X inventory: {counts[0]} DLLs, {counts[1]} thunks')


def inventory(directory):
    """At build time, check every GE DLL without writing any GE binaries."""
    files = {}
    for path in sorted(directory.glob('*.dll')):
        data = path.read_bytes()
        patched, targets = rewrite(data)
        if not targets:
            continue
        pe = Image(patched)
        for rva, target in targets.items():
            at = pe.offset(rva, 16)
            rel, = struct.unpack_from('<i', pe.view, at + 10)
            if pe.view[at:at + 10] != HOTPATCH + JUMP or rva + 14 + rel != target:
                raise ValueError(f'{path}: changed import at {rva:#x}')
        if rewrite(patched)[1]:
            raise ValueError(f'{path}: remaining bare import thunks')
        files[path.name] = {'thunks': len(targets), 'sha256': hashlib.sha256(patched).hexdigest()}
    check_counts(files)
    return files


def install(directory, files):
    """Apply the build-verified changes inside the private staging tree."""
    check_counts(files)
    for name, expected in files.items():
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError(f'invalid GE DLL: {name}')
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == expected['sha256']:
            continue
        patched, targets = rewrite(data)
        if (len(targets) != expected['thunks']
                or hashlib.sha256(patched).hexdigest() != expected['sha256']):
            raise ValueError(f'{name}: ARM64X hotpatch does not match the packaged manifest')
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            temporary = Path(staging) / name
            temporary.write_bytes(patched)
            temporary.chmod(stat.S_IMODE(path.stat().st_mode))
            temporary.replace(path)
