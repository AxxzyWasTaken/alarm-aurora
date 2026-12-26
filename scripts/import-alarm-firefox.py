#!/usr/bin/env python3
"""Import Arch Linux ARM's Firefox recipe into packages/firefox with Aurora's changes.

The recipe is archlinuxarm/PKGBUILDs extra/firefox at the newest commit that
touched it, with these PKGBUILD edits (see `edit_pkgbuild`):

- add rdd-v4l2-request.patch (V4L2 stateless decoders in the RDD sandbox,
  Mozilla bug 2080696, and sysinfo in the RDD sandbox for Mesa's zink
  driver) and wayland-shm-texture2d.patch (SHM video frames on the Wayland
  WebRender compositor path are Texture2D, backport from Mozilla bug
  2084900); prepare() applies every *.patch source;
- pkgrel N becomes N.5, so the rebuild replaces ALARM's firefox N;
- arch is aarch64 (the native builder's CARCH);
- Arch's Google API key is for Arch Linux only, so it is not used: the build
  has no Google key (as any build without one);
- the release tarball is pinned by its SHA-256/BLAKE2 sums instead of the
  detached signature, which needs Mozilla's key in the builder's keyring.
"""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packages' / 'firefox'
UPSTREAM = 'archlinuxarm/PKGBUILDs'
PATH = 'extra/firefox'
OURS = {
    'rdd-v4l2-request.patch': 'V4L2 stateless decoders in RDD (Mozilla bug 2080696)',
    'wayland-shm-texture2d.patch': 'Wayland SHM video textures are Texture2D (Mozilla bug 2084900 backport)',
    'v4l2m2m-hw-encode.patch': 'V4L2 M2M hardware H.264/HEVC encoding in RDD',
    'wayland-native-video-layers-sdr-scanout.patch': 'Wayland native video layers for SDR underlay/scanout on Apple Silicon (Mesa/AGX)',
}
# Besides PKGBUILD and LICENSE, every local file the recipe's source array
# names is imported (local_sources), so a patch ALARM adds is never left behind.
KEEP = ('PKGBUILD', 'LICENSE')
SUBREL = 5


def once(text, pattern, replacement, what):
    if len(re.findall(pattern, text, flags=re.M)) != 1:
        raise SystemExit(f'PKGBUILD: {what}: expected exactly one match for {pattern!r}')
    return re.sub(pattern, replacement, text, count=1, flags=re.M)


def array(text, name):
    match = re.search(rf'^{name}=\((.*?)\)$', text, re.M | re.S)
    if not match:
        raise SystemExit(f'PKGBUILD: no {name} array')
    return match


def local_sources(text):
    """File names of the source array entries that are not URLs, in order."""
    pkgname = re.search(r'^pkgname=(\S+)$', text, re.M)
    if not pkgname:
        raise SystemExit('PKGBUILD: no pkgname')
    names = []
    for line in array(text, 'source')[1].splitlines():
        entry = line.split('#', 1)[0].strip().strip('\'"')
        if not entry or '://' in entry:
            continue
        entry = entry.split('::', 1)[0]  # makepkg's file name
        entry = entry.replace('${pkgname}', pkgname[1]).replace('$pkgname', pkgname[1])
        if not re.fullmatch(r'[A-Za-z0-9._+-]+', entry):
            raise SystemExit(f'PKGBUILD: cannot resolve local source {entry!r}')
        names.append(entry)
    return names


def needs_wayland_shm_texture2d(version):
    """Mozilla bug 2084900 (e1da14d64fab) is upstream starting in Firefox 162."""
    match = re.match(r'^(\d+)', version)
    if not match:
        raise SystemExit(f'PKGBUILD: unexpected pkgver {version}')
    return int(match[1]) < 162


def edit_pkgbuild(text, commit, patches):
    """patches: {file name: bytes}, in OURS order."""
    ver_match = re.search(r'^pkgver=(\S+)$', text, re.M)
    if not ver_match:
        raise SystemExit('PKGBUILD: no pkgver')
    if not needs_wayland_shm_texture2d(ver_match[1]):
        patches = {k: v for k, v in patches.items() if k != 'wayland-shm-texture2d.patch'}
    text = once(text, r'^pkgrel=(\d+)$', rf'pkgrel=\g<1>.{SUBREL}', 'pkgrel')
    text = once(text, r'^arch=\(x86_64\)$', 'arch=(aarch64)', 'arch')
    text = once(text, r'^_google_api_key=\S+$', '_google_api_key=', 'Google API key')
    text = once(text, r'^ac_add_options --with-google-location-service-api-keyfile=.*\n', '', 'location key')
    text = once(text, r'^ac_add_options --with-google-safebrowsing-api-keyfile=.*\n', '', 'safebrowsing key')
    text = once(text, r'^(  https://archive\.mozilla\.org/\S+\.source\.tar\.xz)\{,\.asc\}$', r'\g<1>', 'tarball')
    # Drop the signature's SKIP entries (second element) and validpgpkeys.
    for name in ('sha256sums', 'b2sums'):
        match = array(text, name)
        sums = re.findall(r"'([^']*)'", match[1])
        if len(sums) < 2 or sums[1] != 'SKIP':
            raise SystemExit(f'PKGBUILD: {name} does not have the signature second')
        sums = [sums[0]] + sums[2:] + [hashlib.new('sha256' if name == 'sha256sums' else 'blake2b', data).hexdigest()
                                       for data in patches.values()]
        indent = ' ' * (len(name) + 2)
        text = text[:match.start()] + f'{name}=(' + f'\n{indent}'.join(f"'{s}'" for s in sums) + ')' + text[match.end():]
    text = once(text, r'^validpgpkeys=\(\n(?:.*\n)*?\)\n', '', 'validpgpkeys')
    match = array(text, 'source')
    body = match[1].rstrip('\n') + ''.join(f'\n\n  # Aurora: {OURS[name]}\n  {name}' for name in patches) + '\n'
    text = text[:match.start()] + f'source=({body})' + text[match.end():]
    text = once(
        text,
        r'(^pref\("browser\.gnome-search-provider\.enabled", true\);\n)(END$)',
        r'\g<1>\n// Aurora: enable remote hardware video encoder for V4L2 M2M\npref("media.use-remote-encoder.video.platform", true);\n\g<2>',
        'vendor.js remote video encoder pref',
    )
    header = ('# aurora-builder: heavy\n'
              '# Aurora Silicon: Arch Linux ARM\'s firefox recipe (archlinuxarm/PKGBUILDs\n'
              f'# {PATH} at {commit[:12]}), imported by scripts/import-alarm-firefox.py;\n'
              '# edit that script, not this file.\n')
    return header + text


def api(path):
    request = urllib.request.Request(f'https://api.github.com/{path}', headers={'Accept': 'application/vnd.github+json'})
    try:
        token = subprocess.run(['gh', 'auth', 'token'], capture_output=True, text=True).stdout.strip()
    except FileNotFoundError:
        token = ''
    if token:
        request.add_header('Authorization', f'Bearer {token}')
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--commit', help='archlinuxarm/PKGBUILDs commit (default: newest touching extra/firefox)')
    parser.add_argument('--check', action='store_true', help='fail if packages/firefox differs instead of writing')
    args = parser.parse_args()
    commit = args.commit or api(f'repos/{UPSTREAM}/commits?path={PATH}&per_page=1')[0]['sha']
    def fetch(name):
        return base64.b64decode(api(f'repos/{UPSTREAM}/contents/{PATH}/{name}?ref={commit}')['content'])
    recipe = fetch('PKGBUILD').decode()
    ver_match = re.search(r'^pkgver=(\S+)$', recipe, re.M)
    if not ver_match:
        raise SystemExit('PKGBUILD: no pkgver')
    include_texture2d = needs_wayland_shm_texture2d(ver_match[1])
    patches = {
        name: (PACKAGE / name).read_bytes()
        for name in OURS
        if include_texture2d or name != 'wayland-shm-texture2d.patch'
    }
    wanted = dict(patches)
    wanted['PKGBUILD'] = edit_pkgbuild(recipe, commit, patches).encode()
    for name in KEEP[1:] + tuple(n for n in local_sources(recipe) if n not in KEEP):
        if name in OURS:
            raise SystemExit(f'{UPSTREAM} {PATH} now has its own {name}')
        wanted[name] = fetch(name)
    present = {p.name: p.read_bytes() for p in PACKAGE.iterdir() if p.is_file()}
    if args.check:
        if present != wanted:
            raise SystemExit('packages/firefox is not the import of ' + commit[:12])
        print(f'packages/firefox matches {UPSTREAM} {commit[:12]}')
        return
    for name in set(present) - set(wanted):
        (PACKAGE / name).unlink()
    for name, data in wanted.items():
        if present.get(name) != data:
            (PACKAGE / name).write_bytes(data)
    version = re.search(r'^pkgver=(\S+)$', wanted['PKGBUILD'].decode(), re.M)[1]
    print(f'Imported Firefox {version} from {UPSTREAM} {commit[:12]}')


if __name__ == '__main__':
    sys.dont_write_bytecode = True
    main()
