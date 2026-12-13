#!/usr/bin/env python3
"""Check that every Mesa recipe patch applies exactly to the pinned source.

The host and x86 guest Mesa recipes carry patches against the aurora-silicon
Mesa commit that sources.json pins. A repin can move the code under a patch,
and makepkg then fails only when a package build reaches prepare(). This
check downloads the pinned archive, verifies its sha256 against the pin, and
dry-runs each recipe patch with --fuzz=0, so a patch that needs rebasing is
caught before any build starts.

    check-mesa-patches.py [--archive FILE]
"""
import argparse
import hashlib
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path
import json

ROOT = Path(__file__).resolve().parents[1]
RECIPES = ('mesa-aurora', 'mesa-aurora-fex-guest')


def recipe_patches(name):
    """The local .patch files a recipe's source array lists, in order."""
    text = (ROOT / 'packages' / name / 'PKGBUILD').read_text()
    source = re.search(r'^source=\((.*?)\)', text, re.M | re.S)
    if not source:
        raise ValueError(f'{name}: no source array')
    names = re.findall(r'''["']?([^\s"'():]+\.patch)["']?''', source[1])
    return [ROOT / 'packages' / name / n for n in names if '::' not in n and '/' not in n]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--archive', type=Path, help='a local copy of the pinned archive')
    args = parser.parse_args()

    pins = json.loads((ROOT / 'sources.json').read_text())
    pin = pins['mesa-aurora']
    for name in RECIPES:
        if pins[name]['commit'] != pin['commit']:
            raise SystemExit(f'{name}: pinned to {pins[name]["commit"]}, not {pin["commit"]}')

    with tempfile.TemporaryDirectory() as temporary:
        archive = args.archive
        if archive is None:
            archive = Path(temporary) / 'mesa.tar.gz'
            with urllib.request.urlopen(pin['source_url'], timeout=300) as response:
                archive.write_bytes(response.read())
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()
        if digest != pin['sha256']:
            raise SystemExit(f'{archive}: sha256 {digest}, pin says {pin["sha256"]}')
        with tarfile.open(archive) as tar:
            tar.extractall(temporary, filter='data')
        tree = Path(temporary) / pin['archive_root']

        failed = False
        for name in RECIPES:
            patches = recipe_patches(name)
            if not patches:
                print(f'{name}: no patches')
            for patch in patches:
                result = subprocess.run(['patch', '--dry-run', '-p1', '--fuzz=0', '-d', str(tree),
                                         '-i', str(patch)], capture_output=True, text=True)
                status = 'ok' if result.returncode == 0 else 'FAILED'
                print(f'{name}: {patch.name}: {status} at {pin["commit"][:12]}')
                if result.returncode:
                    print(result.stdout + result.stderr, end='')
                    failed = True
        if failed:
            raise SystemExit('a Mesa patch does not apply with --fuzz=0; rebase it onto the pinned commit')


if __name__ == '__main__':
    main()
