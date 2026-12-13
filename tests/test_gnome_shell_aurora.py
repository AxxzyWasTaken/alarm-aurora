"""Check gnome-shell-aurora patch sources, b2sums, and prepare() order."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / 'packages/gnome-shell-aurora'
PATCHES = [
    '0001-brightnessManager-Keep-built-in-panel-at-system-brightness.patch',
    '0002-screenShield-Keep-greeter-login-dialog-visible-on-deactivate.patch',
    '0003-userVerifier-Dont-let-a-superseded-begin-keep-calling-itself.patch',
    '0004-userVerifier-Dont-run-onMechanismsChanged-twice-at-once.patch',
    '0005-screencastService-Add-V4L2-H.264-hardware-encoder-pi.patch',
    '0006-status-Leave-capture-icons-to-the-kernel-s-indicator.patch',
]


def recipe(expression):
    return subprocess.check_output(
        ['bash', '-c', 'cd "$1"; source ./PKGBUILD; ' + expression, 'recipe', str(RECIPE)],
        text=True,
    )


class GnomeShellAuroraTests(unittest.TestCase):
    def test_every_patch_is_a_checked_source(self):
        sources = recipe('printf "%s\\n" "${source[@]}"').split()
        sums = recipe('printf "%s\\n" "${b2sums[@]}"').split()
        self.assertEqual(len(sources), len(sums))
        self.assertEqual([s for s in sources if s.endswith('.patch')], PATCHES)
        self.assertEqual(sorted(p.name for p in RECIPE.glob('*.patch')), PATCHES)
        for source, digest in zip(sources, sums):
            if '://' not in source:
                with self.subTest(source=source):
                    self.assertEqual(hashlib.blake2b((RECIPE / source).read_bytes()).hexdigest(), digest)

    def test_prepare_applies_patches_in_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            srcdir = Path(temporary)
            (srcdir / 'gnome-shell').mkdir()
            (srcdir / 'libgnome-volume-control').mkdir()
            bin_dir = srcdir / 'bin'
            bin_dir.mkdir()
            log = srcdir / 'applied'
            fake = bin_dir / 'git'
            fake.write_text('#!/bin/bash\nprintf "%s\\n" "${@: -1}" >> "$PATCH_LOG"\n')
            fake.chmod(0o755)
            env = {**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}', 'PATCH_LOG': str(log)}
            subprocess.run(
                ['bash', '-euo', 'pipefail', '-c', 'source "$1"; cd "$2"; prepare',
                 'prepare', str(RECIPE / 'PKGBUILD'), str(srcdir)],
                env=env, check=True, stdout=subprocess.DEVNULL,
            )
            self.assertEqual(log.read_text().split(), ['../' + name for name in PATCHES])


if __name__ == '__main__':
    unittest.main()
