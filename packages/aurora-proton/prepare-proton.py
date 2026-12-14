#!/usr/bin/env python3
"""Prepare a writable native GE tool from a pinned archive and packaged replacements."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

NTDLL_TARGET = 'files/lib/wine/aarch64-unix/ntdll.so'


def digest(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = path.lstat()
    if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o022):
        raise ValueError(f'not a private user-owned directory: {path}')
    path.chmod(0o700)


@contextlib.contextmanager
def installation_lock(root):
    descriptor = os.open(root / '.prepare.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid():
            raise ValueError('unsafe Proton preparation lock')
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def report_progress(message):
    print(message, file=sys.stderr)
    if not (os.environ.get('WAYLAND_DISPLAY') or os.environ.get('DISPLAY')):
        return
    try:
        subprocess.run(['notify-send', 'Aurora Proton', message], timeout=2,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        # A desktop notification is optional, even when running under a display.
        pass


def verified_archive(manifest, cache, offline=None):
    if offline:
        archive = Path(offline)
        if digest(archive) != manifest['archive_sha256']:
            raise ValueError('offline GE archive does not match its pinned SHA256')
        return archive
    private_directory(cache)
    archive = cache / (manifest['archive_sha256'] + '.tar.gz')
    if archive.is_file() and digest(archive) == manifest['archive_sha256']:
        return archive
    report_progress(f"Downloading {manifest['archive_name']} for Aurora Proton…")
    descriptor, temporary = tempfile.mkstemp(prefix='.download.', dir=cache)
    temporary = Path(temporary)
    checksum = hashlib.sha256()
    try:
        with os.fdopen(descriptor, 'wb') as output, urllib.request.urlopen(
                manifest['archive_url'], timeout=60) as source:
            remaining = manifest['archive_bytes']
            while chunk := source.read(min(1024 * 1024, remaining + 1)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError('GE download exceeds its pinned archive size')
                output.write(chunk)
                checksum.update(chunk)
            if remaining:
                raise ValueError('GE download is shorter than its pinned archive size')
            if checksum.hexdigest() != manifest['archive_sha256']:
                raise ValueError('GE download does not match its pinned SHA256')
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, archive)
        return archive
    finally:
        temporary.unlink(missing_ok=True)


def extract(archive, directory, root_name):
    with tarfile.open(archive, 'r:*') as source:
        members = source.getmembers()
        for member in members:
            parts = PurePosixPath(member.name).parts
            if not parts or parts[0] != root_name or '..' in parts:
                raise ValueError(f'unexpected GE archive path: {member.name}')
        source.extractall(directory, members=members, filter='data')
    return directory / root_name


def managed_target(target, source):
    if not target.exists() and not target.is_symlink():
        return False
    marker = target / '.aurora-proton-source'
    if (not target.is_symlink() and target.is_dir() and marker.is_file()
            and not marker.is_symlink() and marker.read_text().strip() == str(source)):
        return True
    raise FileExistsError(f'refusing to overwrite existing compatibility tool: {target}')


def safe_relpath(value, label):
    if not isinstance(value, str) or not value or value.startswith('/'):
        raise ValueError(f'invalid {label} path in packaged Proton manifest')
    parts = PurePosixPath(value).parts
    if not parts or any(part in ('', '.', '..') for part in parts):
        raise ValueError(f'invalid {label} path in packaged Proton manifest')
    return Path(*parts)


def parse_replacements(manifest):
    raw = manifest.get('replacements')
    if raw is None:
        return [(Path(NTDLL_TARGET), Path('ntdll.so'), manifest['ntdll_sha256'])]
    if not isinstance(raw, dict) or NTDLL_TARGET not in raw:
        raise ValueError('invalid packaged Proton manifest')
    entries = []
    for target_rel, record in raw.items():
        if not isinstance(record, dict):
            raise ValueError('invalid packaged Proton manifest')
        target_path = safe_relpath(target_rel, 'replacement target')
        source_path = safe_relpath(record.get('source', ''), 'replacement source')
        expected = record.get('sha256', '')
        if not re.fullmatch(r'[0-9a-f]{64}', expected):
            raise ValueError('invalid replacement digest in packaged Proton manifest')
        if target_rel == NTDLL_TARGET and expected != manifest['ntdll_sha256']:
            raise ValueError('packaged Proton manifest ntdll digest mismatch')
        entries.append((target_path, source_path, expected))
    return entries


def prepare(source, data, cache, offline=None):
    source = Path(source).resolve(strict=True)
    manifest = json.loads((source / 'manifest.json').read_text())
    if (manifest.get('schema') not in (1, 2)
            or (manifest['schema'] == 2 and not isinstance(manifest.get('arm64x'), dict))
            or not re.fullmatch(r'[0-9a-f]{64}', manifest.get('archive_sha256', ''))
            or not re.fullmatch(r'[0-9a-f]{64}', manifest.get('ntdll_sha256', ''))
            or not manifest.get('archive_url', '').startswith('https://')
            or not isinstance(manifest.get('archive_bytes'), int) or manifest['archive_bytes'] <= 0
            or not re.fullmatch(r'[A-Za-z0-9_.-]+', manifest.get('archive_root', ''))
            or manifest['archive_root'] in ('.', '..')):
        raise ValueError('invalid packaged Proton manifest')
    replacements = parse_replacements(manifest)
    root = Path(data) / 'aurora-proton'
    private_directory(root)
    target = root / source.name
    with installation_lock(root):
        if managed_target(target, source):
            return target
        verified_files = []
        for target_rel, source_rel, expected_sha in replacements:
            replacement = source / source_rel
            if (replacement.is_symlink() or not replacement.is_file()
                    or not replacement.resolve().is_relative_to(source)):
                raise ValueError(f'missing packaged replacement: {source_rel}')
            if digest(replacement) != expected_sha:
                raise ValueError(f'packaged {source_rel.name} does not match its recorded SHA256')
            verified_files.append((target_rel, replacement))
        archive = verified_archive(manifest, Path(cache) / 'aurora-proton', offline)
        report_progress('Preparing the writable Aurora Proton tool…')
        with tempfile.TemporaryDirectory(prefix='.install.', dir=root) as temporary:
            payload = extract(archive, Path(temporary), manifest['archive_root'])
            required = [Path('proton'), Path('compatibilitytool.vdf'), *[rel for rel, _ in verified_files]]
            for name in required:
                path = payload / name
                if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(payload):
                    raise ValueError(f'invalid GE tool member: {name}')
            for path in [payload, *payload.rglob('*')]:
                if not path.is_symlink():
                    path.chmod(path.stat().st_mode | stat.S_IRUSR | stat.S_IWUSR
                               | (stat.S_IXUSR if path.is_dir() else 0))
            for target_rel, replacement in verified_files:
                shutil.copyfile(replacement, payload / target_rel)
            if manifest['schema'] == 2:
                import arm64x
                windows = payload.resolve() / 'files/lib/wine/aarch64-windows'
                if windows.resolve() != windows:
                    raise ValueError('invalid GE Windows DLL directory')
                arm64x.install(windows, manifest['arm64x'])
            compatibility = payload / 'compatibilitytool.vdf'
            text = compatibility.read_text()
            if manifest['original_tool'] not in text:
                raise ValueError('GE compatibility-tool identifier is missing')
            compatibility.write_text(text.replace(manifest['original_tool'], manifest['tool']))
            (payload / '.aurora-proton-source').write_text(str(source) + '\n')
            # GNU mv uses RENAME_NOREPLACE for --no-clobber. Staging and target
            # share the same parent filesystem; never replace an unmanaged path.
            subprocess.run(['mv', '-T', '--no-clobber', str(payload), str(target)], check=True)
            if payload.exists():
                raise FileExistsError(f'compatibility-tool target appeared during installation: {target}')
            if not managed_target(target, source):
                raise ValueError('Proton installation did not publish a complete tool')
            return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    arguments = parser.parse_args()
    home = Path.home()
    try:
        target = prepare(arguments.source, os.environ.get('XDG_DATA_HOME') or home / '.local/share',
                         os.environ.get('XDG_CACHE_HOME') or home / '.cache',
                         os.environ.get('AURORA_PROTON_ARCHIVE'))
    except (OSError, ValueError, tarfile.TarError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'aurora-proton: {error}\n')
    print(target)


if __name__ == '__main__':
    main()
