"""FFmpeg and gst-plugins-good are ALARM's recipes plus the V4L2 ProRes patches."""
import hashlib
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
FFMPEG_PATCHES = [
    '0001-avcodec-v4l2_buffers-use-the-driver-s-strides-for-si.patch',
    '0002-avcodec-v4l2_context-pick-the-raw-V4L2-format-the-dr.patch',
    '0003-avcodec-v4l2_m2m-add-ProRes-decoder-and-encoder.patch',
    '0004-avcodec-v4l2_m2m-pass-ProRes-encoder-colour-tags.patch',
    'ffmpeg-first-packet-headers.patch',
    'ffmpeg-v4l2-early-eof.patch',
    'ffmpeg-v4l2-output-color.patch',
    'ffmpeg-v4l2-mjpeg-decoder.patch',
    'ffmpeg-v4l2-mjpeg-encoder.patch',
    'ffmpeg-v4l2-mjpeg-size-change.patch',
    'ffmpeg-v4l2-hevc-p010.patch',
]
GST_PATCHES = ['0001-v4l2-add-ProRes-decoder-and-encoder.patch',
               '0002-v4l2videodec-switch-to-a-supported-capture-format-be.patch',
               '0003-v4l2videoenc-offset-DTS-and-set-min-pts-when-B-frames.patch',
               '0004-v4l2-preserve-mplane-output-plane-offsets.patch',
               '0005-v4l2bufferpool-block-group-released-during-streamoff.patch']


def recipe(name, expression):
    return subprocess.check_output(['bash', '-c', 'cd "$1"; source ./PKGBUILD; ' + expression,
                                    'recipe', str(ROOT / 'packages' / name)], text=True)


class ProResV4l2Tests(unittest.TestCase):
    def test_every_local_source_is_checked(self):
        for name in ('ffmpeg', 'gst-plugins-good'):
            sources = recipe(name, 'printf "%s\\n" "${source[@]}"').split()
            sums = recipe(name, 'printf "%s\\n" "${b2sums[@]}"').split()
            self.assertEqual(len(sources), len(sums), name)
            for source, digest in zip(sources, sums):
                if '://' not in source:
                    with self.subTest(package=name, source=source):
                        data = (ROOT / 'packages' / name / source).read_bytes()
                        self.assertEqual(hashlib.blake2b(data).hexdigest(), digest)

    def test_patches_are_sources_and_applied(self):
        for name, patches in (('ffmpeg', FFMPEG_PATCHES), ('gst-plugins-good', GST_PATCHES)):
            sources = recipe(name, 'printf "%s\\n" "${source[@]}"').split()
            prepare = recipe(name, 'declare -f prepare')
            for patch in patches:
                with self.subTest(package=name, patch=patch):
                    self.assertIn(patch, sources)
                    self.assertIn('../' + patch, prepare)

    def test_ffmpeg_requires_v4l2_mem2mem_and_replaces_alarm(self):
        text = (ROOT / 'packages/ffmpeg/PKGBUILD').read_text()
        self.assertIn('    --enable-v4l2-m2m \\\n', text)
        # ALARM's 2:9.1-4; the Aurora pkgrel sorts above it.
        self.assertEqual(recipe('ffmpeg', 'echo "$epoch:$pkgver-$pkgrel"').strip(), '2:9.1-4.5')
        # Record the x265 soname so pacman -Syu refuses an incompatible x265 upgrade.
        pkg_fn = recipe('ffmpeg', 'declare -f package')
        self.assertIn('libx265.so', pkg_fn)

    def test_gst_plugins_good_installs_with_alarms_gstreamer_rebuilds(self):
        depends = recipe('gst-plugins-good', 'printf "%s\\n" "${depends[@]}"').split()
        # ALARM's split packages pin each other at pkgver-pkgrel; this one
        # must not, or ALARM's next GStreamer rebuild cannot install.
        pkgver = recipe('gst-plugins-good', 'echo "$pkgver"').strip()
        self.assertIn(f'gstreamer>={pkgver}', depends)
        self.assertIn(f'gst-plugins-base-libs>={pkgver}', depends)
        self.assertFalse([d for d in depends if d.startswith('gst') and '=' in d and '>=' not in d])
        # ALARM's pkgrel N becomes N.M here, so this build sorts above ALARM's.
        self.assertRegex(recipe('gst-plugins-good', 'echo "$pkgrel"').strip(), r'^[0-9]+\.[0-9]+$')
        build = recipe('gst-plugins-good', 'declare -f build')
        # ALARM ships these plugins in gst-plugin-gtk, -qmlgl and -qml6.
        for option in ('gtk3', 'qt5', 'qt6'):
            self.assertIn(f'-D {option}=disabled', build)


if __name__ == '__main__':
    unittest.main()
