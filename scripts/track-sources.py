#!/usr/bin/env python3
"""Propose Arch Linux ARM recipe updates for tracked upstream branches.

`plan` is read-only with respect to GitHub: it writes a patch and a result
record under --output. `open-pr` and `merge` act on GitHub with the workflow
token. See docs/updates.md.
"""
from pathlib import Path
import re
import json
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import trackerlib as tl  # noqa: E402
import updatelib as lib  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SINGLE_ARCHIVE_RECIPES = (
    'aurora-camera-denoise', 'aurora-diag', 'aurora-firstboot', 'aurora-kbd-light', 'aurora-neo-platform-config',
    'aurora-xart', 'libva-v4l2-request-avd', 'speakerguardd-v2', 'upower-aurora',
)
GIT_RECIPES = ('alsa-ucm-conf-aurora', 'aurora-bless', 'aurora-speaker-upgrade', 'uboot-aurora')
RECIPES = {'kernel-aurora': 'linux-aurora', 'aura': 'aura', 'mesa-aurora': 'mesa-aurora',
           'fex-emu': 'fex-emu', 'aurora-steam-native': 'aurora-steam-native',
           'aurora-stub-tools': 'aurora-stub-tools',
           **{name: name for name in SINGLE_ARCHIVE_RECIPES + GIT_RECIPES}}
KINDS = {'kernel-aurora': 'kernel', 'mesa-aurora': 'mesa'}
CI_WORKFLOWS = ['packages.yml']
# The only files a tracker proposal may change.
PATCH_PATHS = [r'sources\.json', r'packages/(linux-aurora|aura|mesa-aurora|mesa-aurora-fex-guest|aurora-flatpak-gl|aurora-flatpak-gl-x86_64|fex-emu|aurora-steam-native|aurora-stub-tools)/[^/]+',
               rf"packages/({'|'.join(SINGLE_ARCHIVE_RECIPES + GIT_RECIPES)})/PKGBUILD"]
# FEX tips are reported for manual updates. Both host and Proton recipes must
# move with the reviewed gitlinks and Proton's versioned corresponding source.


def sync_mesa_consumers(root, pin=None):
    """The host, x86 guest and Flatpak drivers are one source/version unit."""
    host = (root / 'packages/mesa-aurora/PKGBUILD').read_text()
    fields = {key: re.search(rf'^{key}=(.*)$', host, re.M)[1]
              for key in ('epoch', 'pkgver', 'pkgrel', '_commit')}
    if pin is None:
        pin = json.loads((root / 'sources.json').read_text())['mesa-aurora']
    if pin['commit'] != fields['_commit']:
        raise ValueError('Mesa source pin must move before its recipes')
    for name in ('mesa-aurora-fex-guest', 'aurora-flatpak-gl', 'aurora-flatpak-gl-x86_64'):
        pkgbuild = root / 'packages' / name / 'PKGBUILD'
        text = pkgbuild.read_text()
        old_sha = re.search(r'^_sha256=(.*)$', text, re.M)[1]
        for key, value in {**fields, '_sha256': pin['sha256']}.items():
            text, count = re.subn(rf'^{key}=.*$', f'{key}={value}', text, flags=re.M)
            if count != 1:
                raise ValueError(f'{name}: expected one {key} assignment')
        # FEX consumes the archive directly; Flatpak substitutes it in its manifest.
        text = text.replace(old_sha, pin['sha256'])
        pkgbuild.write_text(text)
    path = root / 'sources.json'
    sources = json.loads(path.read_text())
    sources['mesa-aurora-fex-guest'] = dict(pin)
    path.write_text(json.dumps(sources, indent=2) + '\n')


def local_sources(directory):
    """Digests of the recipe's local files, to refresh sha256sums afterwards."""
    return {path.name: lib.sha256_file(path) for path in directory.iterdir()
            if path.is_file() and path.name != 'PKGBUILD'}


def full_version(text):
    """pacman's [epoch:]pkgver-pkgrel of a PKGBUILD whose pkgver may be built
    from shell variables (the kernel's ${_auroraver}.aurora${_aurorarel})."""
    values = dict(re.findall(r'^(\w+)="?([^"\n]*)"?$', text, re.M))
    expand = lambda value: re.sub(r'\$\{?(\w+)\}?', lambda m: values.get(m[1], ''), value)
    epoch = values.get('epoch')
    return (f'{epoch}:' if epoch else '') + expand(values['pkgver']) + '-' + values['pkgrel']


def update_recipe(root, item, today):
    """Apply one source update to its PKGBUILD. Returns review notes."""
    key = item['key']
    directory = root / 'packages' / RECIPES[key]
    pkgbuild = directory / 'PKGBUILD'
    before = local_sources(directory)
    previous = full_version(pkgbuild.read_text())
    if key in SINGLE_ARCHIVE_RECIPES + GIT_RECIPES + ('aurora-stub-tools',):
        recipe_files = (pkgbuild,)
    else:
        recipe_files = sorted(p for p in directory.iterdir() if p.is_file())
    for path in recipe_files:
        text = path.read_text()
        # Comments may cite earlier commits; only assignments and data move.
        # Stage 1 and aurora-installer stay separately pinned.
        updated = ''.join(
            line if (line.lstrip().startswith('#')
                     or (key == 'aura' and line.startswith('_stage1_commit='))
                     or (key == 'aurora-stub-tools' and line.startswith('_installer_commit=')))
            else tl.replace_commit(line, item['old'], item['new'])
            for line in text.splitlines(keepends=True)
        )
        if updated != text:
            path.write_text(updated)
    text = pkgbuild.read_text()
    if f'_commit={item["new"]}' not in text:
        raise ValueError(f'{key}: PKGBUILD does not pin _commit to the new commit')
    notes = []
    if key == 'aura':
        # The packaging date; same-day updates differ by pkgrel.
        stamp = today.strftime('%Y%m%d')
        text, _, _ = tl.bump_assignment(
            text, 'pkgver', lambda value: re.sub(r'\.r\d{8}$', '', value) + '.r' + stamp)
    elif key == 'mesa-aurora':
        # 26.3.0-devel at bfb73507d0b, merged upstream 2026-10-23 02:20 UTC:
        # 26.3.0_devel.202610230220.bfb73507d0b. The upstream commit time
        # orders same-day updates; a bare date and a hash would not.
        upstream = item['upstream_version'].replace('-', '_')
        stamp = ''.join(ch for ch in item['new_date'] if ch.isdigit())[:12]
        text, _, _ = tl.bump_assignment(
            text, 'pkgver', lambda _: f'{upstream}.{stamp}.{item["new"][:11]}')
    elif key == 'kernel-aurora':
        # The version is the shared build's release: 7.3.0-aurora2 -> 7.3.0.aurora2.
        payload = item['payload']
        version, build = payload['payload_release'].split('-aurora')
        old_sha = re.search(r'^_sha256=(.*)$', text, re.M)[1]
        text = text.replace(old_sha, payload['payload_sha256'])
        text, _, _ = tl.bump_assignment(text, '_auroraver', lambda _: tl.pacman_version(version))
        text, _, _ = tl.bump_assignment(text, '_aurorarel', lambda _: build)
    elif key in ('fex-emu', 'aurora-steam-native'):
        # <base>.r<upstream commit time>.<commit>: 2610.r202611030240.3f4ee4277f1.
        pin = json.loads((root / 'sources.json').read_text())[key]
        old_sha = re.search(r'^_sha256=(.*)$', text, re.M)[1]
        text = text.replace(old_sha, pin['sha256'])
        stamp = ''.join(ch for ch in item['new_date'] if ch.isdigit())[:12]
        text, _, _ = tl.bump_assignment(
            text, 'pkgver', lambda value: f'{value.split(".r")[0]}.r{stamp}.{item["new"][:11]}')
    elif key == 'aurora-stub-tools':
        digest = tl.load_pins(root)[key]['sha256']
        text, matches = re.subn(r'^_sha256=[0-9a-f]{64}$', f'_sha256={digest}', text, flags=re.M)
        if matches != 1:
            raise ValueError(f'{key}: expected one _sha256 assignment in PKGBUILD')
    elif key in SINGLE_ARCHIVE_RECIPES:
        digest = tl.load_pins(root)[key]['sha256']
        text, matches = re.subn(r"^sha256sums=\('[0-9a-f]{64}'(?=\s|\))",
                                f"sha256sums=('{digest}'", text, flags=re.M)
        if matches != 1:
            raise ValueError(f'{key}: expected the source archive checksum first in PKGBUILD')
    elif key in GIT_RECIPES:
        if not re.search(r'^source=\("[^":]+::git\+(?:\$url|https://[^"]+)\.git#commit=\$_commit"(?:\s|\))', text, re.M):
            raise ValueError(f'{key}: expected a Git source pinned by _commit')
    else:
        raise ValueError(f'no recipe adapter for {key}')
    reset = full_version(text).rsplit('-', 1)[0] != previous.rsplit('-', 1)[0]
    def bump_pkgrel(value):
        if reset:
            return '1'
        if '.' in value:
            head, tail = value.rsplit('.', 1)
            return f'{head}.{int(tail) + 1}'
        return str(int(value) + 1)
    text, _, _ = tl.bump_assignment(text, 'pkgrel', bump_pkgrel)
    pkgbuild.write_text(text)
    tl.refresh_pkgbuild_checksums(directory, before)
    item['package_version'] = full_version(text)
    if lib.alpm_vercmp(item['package_version'], previous) <= 0:
        raise ValueError(f'{key}: {item["package_version"]} would not upgrade {previous}')
    if key == 'mesa-aurora':
        sync_mesa_consumers(root)
    return notes


def run_checks(root):
    subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_*.py'],
                   cwd=root, check=True)
    for path in sorted((root / 'packages').glob('*/PKGBUILD')):
        subprocess.run(['bash', '-n', str(path)], check=True)


def extra_archives():
    """Published corresponding-source tarballs (pin["corresponding_source"]): the
    mirror keeps and digest-checks them although the pin itself is upstream-only."""
    pins = tl.load_pins(ROOT)
    return {entry['archive_file']: (entry['source_url'], entry['sha256'])
            for entry in (pin.get('corresponding_source') for pin in pins.values()) if entry}


def ci_inputs(packages):
    if 'mesa-aurora' in packages:
        packages = sorted(set(packages) | {'mesa-aurora-fex-guest', 'aurora-flatpak-gl', 'aurora-flatpak-gl-x86_64'})
    return {'packages.yml': {'packages': ' '.join(packages)}}


if __name__ == '__main__':
    tl.main(sys.modules[__name__])
