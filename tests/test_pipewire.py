"""PipeWire is ALARM's recipe plus the Aurora patches Fedora carries."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RECIPE = ROOT / 'packages/pipewire'
PATCHES = [
    '1000-module-raop-match-an-RTSP-reply-without-CSeq-to-the-.patch',
    '1001-module-raop-sink-say-why-a-receiver-session-was-drop.patch',
    '1002-module-raop-sink-default-sess.latency.msec-to-whole-.patch',
    '1003-module-raop-discover-reload-a-sink-that-unloaded-its.patch',
    '1004-module-raop-sink-give-up-on-a-session-that-never-rea.patch',
    '1005-filter-graph-follow-plugin-latency-after-activation.patch',
    '1006-filter-graph-keep-the-software-volume-at-unity-on-ev.patch',
    '1007-alsa-back-off-a-refused-snd_pcm_start-and-rate-limit.patch',
    '1008-alsa-a-start-on-a-suspended-PCM-is-expected-not-an-error.patch',
    '1009-alsa-put-the-ELD-product-name-on-HDMI-DP-nodes.patch',
    '1010-alsa-prepare-a-stream-again-after-its-start-failed.patch',
    '1011-alsa-announce-an-HDMI-DP-node-again-when-its-monitor.patch',
    '1012-alsa-use-the-ELD-product-name-as-the-HDMI-DP-node-an.patch',
    '1013-impl-node-don-t-update-the-driver-pending-state.patch',
    '1014-impl-node-remove-pending-from-peers-of-inactive-node.patch',
    '1015-filter-graph-let-a-volume-control-carry-the-mute-sof.patch',
    '1016-impl-node-preserve-async-slot-parity-on-driver-change.patch',
    '1017-filter-graph-connect-a-NULL-process-buffer-like-an-u.patch',
]


def recipe(expression):
    return subprocess.check_output(['bash', '-c', 'cd "$1"; source ./PKGBUILD; ' + expression,
                                    'recipe', str(RECIPE)], text=True)


class PipeWireTests(unittest.TestCase):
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

    def test_prepare_applies_the_patches_in_order(self):
        with tempfile.TemporaryDirectory() as temporary:
            srcdir = Path(temporary)
            (srcdir / 'pipewire').mkdir()
            bin_dir = srcdir / 'bin'
            bin_dir.mkdir()
            log = srcdir / 'applied'
            fake = bin_dir / 'patch'
            fake.write_text('#!/bin/bash\nprintf "%s\\n" "${@: -1}" >> "$PATCH_LOG"\n')
            fake.chmod(0o755)
            env = {**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}', 'PATCH_LOG': str(log)}
            subprocess.run(['bash', '-euo', 'pipefail', '-c', 'source "$1"; cd "$2"; prepare',
                            'prepare', str(RECIPE / 'PKGBUILD'), str(srcdir)],
                           env=env, check=True, stdout=subprocess.DEVNULL)
            self.assertEqual(log.read_text().split(), ['../' + name for name in PATCHES])

    def test_release_replaces_alarm_and_runs_the_test_suite(self):
        text = (RECIPE / 'PKGBUILD').read_text()
        self.assertEqual(recipe('echo "$epoch:$pkgver"').strip(), '1:1.6.11')
        # ALARM's 1:1.6.11-2; a dotted pkgrel sorts above it.
        self.assertRegex(recipe('echo "$pkgrel"').strip(), r'^2\.[1-9][0-9]*$')
        self.assertEqual(recipe('echo "${arch[*]}"').strip(), 'aarch64')
        self.assertIn('6fa5f72fa1cc7cf3b37a61a2bd44d92a9e230db8', text)
        self.assertRegex(text, re.compile(r'^check\(\) \{\n  meson test -C build', re.M))
        # Every split package requires the exact matching build.
        self.assertIn('"libpipewire=$epoch:$pkgver-$pkgrel"', text)

    def test_audio_split_provides_the_speaker_graph_level(self):
        # speakerguardd-v2 requires it; stock PipeWire never provides it.
        text = (RECIPE / 'PKGBUILD').read_text()
        audio = text.split('package_pipewire-audio() {', 1)[1].split('\n}', 1)[0]
        self.assertIn('pipewire-speaker-graph=3', audio)
        # Level 2's fixes are applied in this build.
        for name in ('1006-filter-graph-keep-the-software-volume-at-unity-on-ev.patch',
                     '1007-alsa-back-off-a-refused-snd_pcm_start-and-rate-limit.patch',
                     '1008-alsa-a-start-on-a-suspended-PCM-is-expected-not-an-error.patch',
                     '1010-alsa-prepare-a-stream-again-after-its-start-failed.patch'):
            self.assertIn(name, recipe('printf "%s\\n" "${source[@]}"').split())
        others = text.replace(audio, '')
        self.assertNotIn('pipewire-speaker-graph', others)


if __name__ == '__main__':
    unittest.main()
