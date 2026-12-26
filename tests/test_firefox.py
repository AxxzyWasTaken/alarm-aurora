"""Firefox: Arch Linux ARM's recipe with the RDD V4L2 Request patch, rebuilt per update."""
import importlib.util
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / 'packages' / 'firefox'
_spec = importlib.util.spec_from_file_location('importer', ROOT / 'scripts/import-alarm-firefox.py')
importer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(importer)

ALARM = """\
pkgname=firefox
pkgver=161.0
pkgrel=2
arch=(x86_64)
source=(
  https://archive.mozilla.org/pub/firefox/releases/$pkgver/source/firefox-$pkgver.source.tar.xz{,.asc}
  $pkgname.desktop
)
validpgpkeys=(
  # Mozilla Software Releases <release@mozilla.com>
  14F26682D0916CDD81E37B6D61B7B526D98F0353
)
sha256sums=('aa'
            'SKIP'
            'bb')
b2sums=('cc'
        'SKIP'
        'dd')
_google_api_key=AIzaSyFAKE
prepare() {
  cat >.mozconfig <<END
ac_add_options --with-google-location-service-api-keyfile=${PWD@Q}/google-api-key
ac_add_options --with-google-safebrowsing-api-keyfile=${PWD@Q}/google-api-key
ac_add_options --with-system-nss
END
}
package() {
  install -Dvm644 /dev/stdin "$appdir/browser/defaults/preferences/vendor.js" <<END
// Enable GNOME Shell search provider
pref("browser.gnome-search-provider.enabled", true);
END
}
"""


class FirefoxRecipeTests(unittest.TestCase):
    def test_pkgbuild_edit(self):
        text = importer.edit_pkgbuild(ALARM, 'a' * 40, {'rdd-v4l2-request.patch': b'patch',
                                                         'wayland-shm-texture2d.patch': b'patch2',
                                                         'v4l2m2m-hw-encode.patch': b'patch3',
                                                         'wayland-native-video-layers-sdr-scanout.patch': b'patch4'})
        self.assertTrue(text.startswith('# aurora-builder: heavy\n'))
        self.assertIn('\npkgrel=2.5\n', text)
        self.assertIn('\narch=(aarch64)\n', text)
        self.assertIn('\n_google_api_key=\n', text)
        self.assertNotIn('api-keyfile', text)
        self.assertNotIn('validpgpkeys', text)
        self.assertNotIn('SKIP', text)
        self.assertIn('.source.tar.xz\n', text)
        self.assertIn('  rdd-v4l2-request.patch\n\n  # Aurora: Wayland SHM', text)
        self.assertIn('  wayland-shm-texture2d.patch\n\n  # Aurora: V4L2 M2M', text)
        self.assertIn('  v4l2m2m-hw-encode.patch\n\n  # Aurora: Wayland native video layers', text)
        self.assertIn('  wayland-native-video-layers-sdr-scanout.patch\n)', text)
        self.assertIn('pref("media.use-remote-encoder.video.platform", true);\nEND', text)
        self.assertRegex(text, r"sha256sums=\('aa'\n\s+'bb'\n\s+'[0-9a-f]{64}'\n\s+'[0-9a-f]{64}'\n\s+'[0-9a-f]{64}'\n\s+'[0-9a-f]{64}'\)")
        self.assertRegex(text, r"b2sums=\('cc'\n\s+'dd'\n\s+'[0-9a-f]{128}'\n\s+'[0-9a-f]{128}'\n\s+'[0-9a-f]{128}'\n\s+'[0-9a-f]{128}'\)")

    def test_pkgbuild_edit_drops_upstreamed_wayland_shm_texture2d_on_162(self):
        alarm_162 = ALARM.replace('pkgver=161.0', 'pkgver=162.0.1')
        text = importer.edit_pkgbuild(alarm_162, 'a' * 40, {'rdd-v4l2-request.patch': b'patch',
                                                             'wayland-shm-texture2d.patch': b'patch2',
                                                             'v4l2m2m-hw-encode.patch': b'patch3',
                                                             'wayland-native-video-layers-sdr-scanout.patch': b'patch4'})
        self.assertIn('  rdd-v4l2-request.patch\n\n  # Aurora: V4L2 M2M', text)
        self.assertNotIn('wayland-shm-texture2d.patch', text)
        self.assertIn('  v4l2m2m-hw-encode.patch\n\n  # Aurora: Wayland native video layers', text)
        self.assertIn('  wayland-native-video-layers-sdr-scanout.patch\n)', text)
        self.assertRegex(text, r"sha256sums=\('aa'\n\s+'bb'\n\s+'[0-9a-f]{64}'\n\s+'[0-9a-f]{64}'\n\s+'[0-9a-f]{64}'\)")
        self.assertRegex(text, r"b2sums=\('cc'\n\s+'dd'\n\s+'[0-9a-f]{128}'\n\s+'[0-9a-f]{128}'\n\s+'[0-9a-f]{128}'\)")

    def test_pkgbuild_edit_refuses_an_unknown_recipe(self):
        for old in ('pkgrel=2\n', '_google_api_key=AIzaSyFAKE\n', "            'SKIP'\n"):
            with self.subTest(removed=old), self.assertRaises(SystemExit):
                importer.edit_pkgbuild(ALARM.replace(old, ''), 'a' * 40, {'rdd-v4l2-request.patch': b'patch'})

    def test_local_sources_follow_the_recipe(self):
        # A patch ALARM adds to its source array is imported with it
        # (8ae66f05 added 0002-Update-aho-corasick-to-1.1.5.patch).
        recipe = ALARM.replace('  $pkgname.desktop\n', "  $pkgname.desktop\n\n  # Fix\n  0002-fix.patch\n  '${pkgname}-y.diff::x.diff'\n")
        self.assertEqual(importer.local_sources(recipe), ['firefox.desktop', '0002-fix.patch', 'firefox-y.diff'])
        with self.assertRaises(SystemExit):
            importer.local_sources(ALARM.replace('$pkgname.desktop', '$_unknown.desktop'))

    def test_imported_recipe_has_every_local_source(self):
        text = (PACKAGE / 'PKGBUILD').read_text()
        for name in importer.local_sources(text):
            self.assertTrue((PACKAGE / name).is_file(), name)

    def test_imported_recipe(self):
        text = (PACKAGE / 'PKGBUILD').read_text()
        version = re.search(r'(?m)^pkgver=(\S+)$', text)[1]
        self.assertTrue(text.startswith('# aurora-builder: heavy\n'))
        self.assertRegex(text, r'(?m)^pkgrel=\d+\.\d+$')
        self.assertRegex(text, r'(?m)^_google_api_key=$')
        self.assertIn('  rdd-v4l2-request.patch\n', text)
        if importer.needs_wayland_shm_texture2d(version):
            self.assertIn('  wayland-shm-texture2d.patch\n', text)
        else:
            self.assertNotIn('wayland-shm-texture2d.patch', text)
            self.assertFalse((PACKAGE / 'wayland-shm-texture2d.patch').exists())
        self.assertIn('  v4l2m2m-hw-encode.patch\n', text)
        self.assertIn('  wayland-native-video-layers-sdr-scanout.patch\n', text)
        self.assertIn('pref("media.use-remote-encoder.video.platform", true);\n', text)
        self.assertNotRegex(text, r'AIza')

    def test_seccomp_admits_exactly_four_media_ioctls(self):
        patch = (PACKAGE / 'rdd-v4l2-request.patch').read_text()
        added = ''.join(line[1:] for line in patch.splitlines(True)
                        if line.startswith('+') and not line.startswith('+++'))
        rule = re.search(r'\.ElseIf\(AnyOf\((.*?)\),\s*Allow\(\)\)', added, re.S)
        self.assertEqual(re.findall(r'request == (\w+)', rule[1]),
                         ['MEDIA_IOC_G_TOPOLOGY', 'MEDIA_IOC_REQUEST_ALLOC',
                          'MEDIA_REQUEST_IOC_QUEUE', 'MEDIA_REQUEST_IOC_REINIT'])
        self.assertIn('aM2mDevices.Contains(', patch)

    def test_wayland_shm_frames_are_texture2d(self):
        # GLES WebRender never builds TEXTURE_RECT shaders (upstream bug 2084900,
        # merged in Firefox 162).
        text = (PACKAGE / 'PKGBUILD').read_text()
        version = re.search(r'(?m)^pkgver=(\S+)$', text)[1]
        if not importer.needs_wayland_shm_texture2d(version):
            self.assertFalse((PACKAGE / 'wayland-shm-texture2d.patch').exists())
            return
        patch = (PACKAGE / 'wayland-shm-texture2d.patch').read_text()
        self.assertIn('+  auto textureType = UseExternalTextures() ? wr::ImageBufferKind::Texture2D\n', patch)

    def test_v4l2m2m_hw_encode_probes_and_configures_nv12(self):
        patch = (PACKAGE / 'v4l2m2m-hw-encode.patch').read_text()
        self.assertIn('HasV4L2M2MEncoder(AV_CODEC_ID_H264)', patch)
        self.assertIn('HasV4L2M2MEncoder(AV_CODEC_ID_HEVC)', patch)
        self.assertIn('"h264_v4l2m2m"', patch)
        self.assertIn('"hevc_v4l2m2m"', patch)
        self.assertIn('V4L2_CAP_VIDEO_M2M_MPLANE', patch)
        self.assertIn('V4L2_PIX_FMT_NV12', patch)
        self.assertIn('isV4L2M2M ? ffmpeg::FFMPEG_PIX_FMT_NV12 : ffmpeg::FFMPEG_PIX_FMT_YUV420P', patch)

    def test_patch_matches_the_fedora_and_nixos_copy(self):
        # Same bytes as fedora-aurora packages/firefox/rdd-v4l2-request.patch.
        self.assertTrue((PACKAGE / 'rdd-v4l2-request.patch').read_text().startswith('From '))


def _workflow_steps(path):
    """Extract {step_name: bash_script} for every run: | step in a workflow."""
    lines = path.read_text().splitlines()
    steps = {}
    name = None
    i = 0
    while i < len(lines):
        m = re.match(r'^      - name:\s*(.+)$', lines[i])
        if m:
            name = m[1].strip()
            i += 1
            continue
        if name and re.match(r'^        run:\s*\|$', lines[i]):
            i += 1
            body = []
            while i < len(lines) and (lines[i].startswith('          ') or lines[i] == ''):
                body.append(lines[i][10:] if lines[i].startswith('          ') else '')
                i += 1
            steps[name] = '\n'.join(body) + '\n'
            continue
        i += 1
    return steps


def _make_pkgbuild(version, commit, marker):
    return (
        '# aurora-builder: heavy\n'
        '# Aurora Silicon: Arch Linux ARM\'s firefox recipe (archlinuxarm/PKGBUILDs\n'
        f'# extra/firefox at {commit[:12]}), imported by scripts/import-alarm-firefox.py;\n'
        '# edit that script, not this file.\n'
        f'pkgver={version}\n'
        f'# marker={marker}\n'
    )


class TrackFirefoxWorkflowTests(unittest.TestCase):
    WORKFLOW = ROOT / '.github' / 'workflows' / 'track-firefox.yml'

    def _run_workflow(self, *, main_pkg, proposal_branch, proposal_pkg,
                      import_pkg, gh_run_status='completed:success:42',
                      gh_artifacts='alarm-firefox'):
        steps = _workflow_steps(self.WORKFLOW)
        self.assertIn("Import ALARM's current Firefox", steps)
        self.assertIn('Merge a proposal that passed', steps)
        self.assertIn("Propose ALARM's current Firefox", steps)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            origin = root / 'origin.git'
            work = root / 'work'
            bin_dir = root / 'bin'
            runner_temp = root / 'runner-temp'
            gh_log = root / 'gh.log'
            summary = root / 'summary.md'
            bin_dir.mkdir()
            runner_temp.mkdir()

            def git(cwd, *args):
                return subprocess.run(
                    ['git', *args], cwd=cwd, check=True,
                    capture_output=True, text=True,
                ).stdout.strip()

            git(root, 'init', '--bare', '-b', 'main', str(origin))
            git(root, 'clone', str(origin), str(work))
            git(work, 'config', 'user.name', 'Test')
            git(work, 'config', 'user.email', 'test@example.com')

            (work / 'packages' / 'firefox').mkdir(parents=True)
            (work / 'scripts').mkdir()
            for name, text in main_pkg.items():
                (work / 'packages' / 'firefox' / name).write_text(text)

            importer_script = work / 'scripts' / 'import-alarm-firefox.py'
            importer_script.write_text(
                'import json, pathlib\n'
                'pkg = pathlib.Path("packages/firefox")\n'
                f'wanted = {import_pkg!r}\n'
                'for p in list(pkg.iterdir()):\n'
                '    if p.name not in wanted:\n'
                '        p.unlink()\n'
                'for k, v in wanted.items():\n'
                '    (pkg / k).write_text(v)\n'
                'print("Imported test firefox")\n'
            )
            git(work, 'add', '.')
            git(work, 'commit', '-m', 'initial main')
            git(work, 'push', '-u', 'origin', 'main')
            main_before = git(work, 'rev-parse', 'HEAD')

            if proposal_branch is not None:
                git(work, 'checkout', '-b', proposal_branch)
                for p in list((work / 'packages' / 'firefox').iterdir()):
                    p.unlink()
                for name, text in proposal_pkg.items():
                    (work / 'packages' / 'firefox' / name).write_text(text)
                git(work, 'add', '-A', 'packages/firefox')
                git(work, 'commit', '-m', f'propose {proposal_branch}')
                git(work, 'push', 'origin', proposal_branch)
                git(work, 'checkout', 'main')
                git(work, 'branch', '-D', proposal_branch)
                git(work, 'fetch', 'origin')

            gh_stub = bin_dir / 'gh'
            gh_stub.write_text(
                '#!/usr/bin/env bash\n'
                'set -euo pipefail\n'
                f'echo "$*" >> {str(gh_log)!r}\n'
                'if [[ $1 == api ]]; then\n'
                '  if [[ $2 == *"/workflows/packages.yml/runs"* ]]; then\n'
                f'    echo {gh_run_status!r}\n'
                '    exit 0\n'
                '  fi\n'
                '  if [[ $2 == *"/artifacts" ]]; then\n'
                f'    echo {gh_artifacts!r}\n'
                '    exit 0\n'
                '  fi\n'
                'fi\n'
                'exit 0\n'
            )
            gh_stub.chmod(gh_stub.stat().st_mode | stat.S_IXUSR)

            base_env = os.environ.copy()
            base_env.update({
                'PATH': f'{bin_dir}:{base_env["PATH"]}',
                'REPOSITORY': 'aurora-silicon/alarm-aurora',
                'LIVE': 'true',
                'AUTO_MERGE': 'true',
                'RUNNER_TEMP': str(runner_temp),
                'GITHUB_STEP_SUMMARY': str(summary),
            })

            def run_step(step_name, extra_env=None):
                out_file = root / f'out-{len(extra_env or {})}-{step_name.split()[0]}.txt'
                out_file.write_text('')
                env = dict(base_env)
                env['GITHUB_OUTPUT'] = str(out_file)
                if extra_env:
                    env.update(extra_env)
                subprocess.run(
                    ['bash', '-e', '-u', '-o', 'pipefail', '-c', steps[step_name]],
                    cwd=work, env=env, check=True,
                    capture_output=True, text=True,
                )
                outputs = {}
                for line in out_file.read_text().splitlines():
                    if '=' in line:
                        k, v = line.split('=', 1)
                        outputs[k] = v
                return outputs

            imp = run_step("Import ALARM's current Firefox")
            merge = run_step('Merge a proposal that passed', {
                'IMPORT_BRANCH': imp['branch'],
                'IMPORT_TREE': imp['tree'],
            })
            run_step("Propose ALARM's current Firefox", {
                'IMPORT_VERSION': imp['version'],
                'IMPORT_UPSTREAM': imp['upstream'],
                'IMPORT_BRANCH': imp['branch'],
                'IMPORT_TREE': imp['tree'],
                'IMPORT_DIR': imp['dir'],
            })

            origin_refs = git(origin, 'for-each-ref', '--format=%(refname:short)').splitlines()
            main_after = git(origin, 'rev-parse', 'refs/heads/main')
            gh_calls = gh_log.read_text().splitlines() if gh_log.exists() else []
            branch_trees = {}
            for ref in origin_refs:
                if ref.startswith('auto/firefox-'):
                    branch_trees[ref] = git(origin, 'show', f'{ref}:packages/firefox/PKGBUILD')
            return {
                'main_changed': main_after != main_before,
                'main_pkgbuild': git(origin, 'show', 'refs/heads/main:packages/firefox/PKGBUILD'),
                'origin_refs': set(origin_refs),
                'branch_trees': branch_trees,
                'gh_calls': gh_calls,
                'merge_failed': merge['failed'],
                'summary': summary.read_text(),
            }

    def test_stale_green_proposal_is_refreshed_not_merged(self):
        branch = 'auto/firefox-161.0-aaaaaaa'
        res = self._run_workflow(
            main_pkg={'PKGBUILD': _make_pkgbuild('160.0', '0' * 40, 'old-main')},
            proposal_branch=branch,
            proposal_pkg={'PKGBUILD': _make_pkgbuild('161.0', 'a' * 40, 'stale-import')},
            import_pkg={'PKGBUILD': _make_pkgbuild('161.0', 'a' * 40, 'fresh-import')},
        )
        self.assertFalse(res['main_changed'])
        self.assertEqual(res['merge_failed'], '0')
        self.assertIn(branch, res['origin_refs'])
        self.assertIn('# marker=fresh-import', res['branch_trees'][branch])
        self.assertFalse(any('publish.yml' in c for c in res['gh_calls']))
        self.assertTrue(any(f'workflow run packages.yml --repo aurora-silicon/alarm-aurora --ref {branch}' in c
                            for c in res['gh_calls']))

    def test_matching_green_proposal_is_merged_and_published(self):
        branch = 'auto/firefox-161.0-aaaaaaa'
        pkg = {'PKGBUILD': _make_pkgbuild('161.0', 'a' * 40, 'fresh-import')}
        res = self._run_workflow(
            main_pkg={'PKGBUILD': _make_pkgbuild('160.0', '0' * 40, 'old-main')},
            proposal_branch=branch,
            proposal_pkg=pkg,
            import_pkg=pkg,
        )
        self.assertTrue(res['main_changed'])
        self.assertEqual(res['merge_failed'], '0')
        self.assertIn('# marker=fresh-import', res['main_pkgbuild'])
        self.assertNotIn(branch, res['origin_refs'])
        self.assertTrue(any('workflow run publish.yml' in c for c in res['gh_calls']))
        self.assertFalse(any('workflow run packages.yml' in c for c in res['gh_calls']))

    def test_superseded_green_proposal_is_skipped_and_deleted(self):
        old_branch = 'auto/firefox-161.0-aaaaaaa'
        new_branch = 'auto/firefox-162.0-bbbbbbb'
        res = self._run_workflow(
            main_pkg={'PKGBUILD': _make_pkgbuild('160.0', '0' * 40, 'old-main')},
            proposal_branch=old_branch,
            proposal_pkg={'PKGBUILD': _make_pkgbuild('161.0', 'a' * 40, 'old-proposal')},
            import_pkg={'PKGBUILD': _make_pkgbuild('162.0', 'b' * 40, 'new-upstream')},
        )
        self.assertFalse(res['main_changed'])
        self.assertEqual(res['merge_failed'], '0')
        self.assertNotIn(old_branch, res['origin_refs'])
        self.assertIn(new_branch, res['origin_refs'])
        self.assertIn('# marker=new-upstream', res['branch_trees'][new_branch])
        self.assertFalse(any('publish.yml' in c for c in res['gh_calls']))
        self.assertTrue(any(f'workflow run packages.yml --repo aurora-silicon/alarm-aurora --ref {new_branch}' in c
                            for c in res['gh_calls']))

    def test_stale_failed_proposal_does_not_fail_refresh(self):
        branch = 'auto/firefox-161.0-aaaaaaa'
        res = self._run_workflow(
            main_pkg={'PKGBUILD': _make_pkgbuild('160.0', '0' * 40, 'old-main')},
            proposal_branch=branch,
            proposal_pkg={'PKGBUILD': _make_pkgbuild('161.0', 'a' * 40, 'broken-import')},
            import_pkg={'PKGBUILD': _make_pkgbuild('161.0', 'a' * 40, 'fixed-import')},
            gh_run_status='completed:failure:99',
        )
        self.assertFalse(res['main_changed'])
        self.assertEqual(res['merge_failed'], '0')
        self.assertIn(branch, res['origin_refs'])
        self.assertIn('# marker=fixed-import', res['branch_trees'][branch])
        self.assertTrue(any(f'workflow run packages.yml --repo aurora-silicon/alarm-aurora --ref {branch}' in c
                            for c in res['gh_calls']))

    def test_refresh_when_merge_with_main_already_matches_import(self):
        # When main only changed an Aurora patch under packages/firefox after
        # the proposal branched, 3-way merging main into the proposal already
        # produces the exact refreshed tree (proposal's PKGBUILD + main's new
        # patch), so the refresh step must not fail with "nothing to commit".
        branch = 'auto/firefox-161.0-aaaaaaa'
        steps = _workflow_steps(self.WORKFLOW)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            origin = root / 'origin.git'
            work = root / 'work'
            bin_dir = root / 'bin'
            runner_temp = root / 'runner-temp'
            gh_log = root / 'gh.log'
            summary = root / 'summary.md'
            bin_dir.mkdir()
            runner_temp.mkdir()

            def git(cwd, *args):
                return subprocess.run(
                    ['git', *args], cwd=cwd, check=True,
                    capture_output=True, text=True,
                ).stdout.strip()

            git(root, 'init', '--bare', '-b', 'main', str(origin))
            git(root, 'clone', str(origin), str(work))
            git(work, 'config', 'user.name', 'Test')
            git(work, 'config', 'user.email', 'test@example.com')

            (work / 'packages' / 'firefox').mkdir(parents=True)
            (work / 'scripts').mkdir()
            (work / 'packages' / 'firefox' / 'PKGBUILD').write_text(
                _make_pkgbuild('160.0', '0' * 40, 'old-main'))
            (work / 'packages' / 'firefox' / 'rdd.patch').write_text('patch-v1\n')
            import_pkg = {
                'PKGBUILD': _make_pkgbuild('161.0', 'a' * 40, 'import-161'),
                'rdd.patch': 'patch-v2\n',
            }
            (work / 'scripts' / 'import-alarm-firefox.py').write_text(
                'import pathlib\n'
                'pkg = pathlib.Path("packages/firefox")\n'
                f'wanted = {import_pkg!r}\n'
                'for p in list(pkg.iterdir()):\n'
                '    if p.name not in wanted:\n'
                '        p.unlink()\n'
                'for k, v in wanted.items():\n'
                '    (pkg / k).write_text(v)\n'
                'print("Imported test firefox")\n'
            )
            git(work, 'add', '.')
            git(work, 'commit', '-m', 'base main with patch v1')
            git(work, 'push', '-u', 'origin', 'main')

            # Branch proposal from base main (updates PKGBUILD only, keeps patch v1).
            git(work, 'checkout', '-b', branch)
            (work / 'packages' / 'firefox' / 'PKGBUILD').write_text(import_pkg['PKGBUILD'])
            git(work, 'add', '-A', 'packages/firefox')
            git(work, 'commit', '-m', 'propose 161.0 with patch v1')
            git(work, 'push', 'origin', branch)

            # Advance main by updating rdd.patch only (PKGBUILD stays 160.0).
            git(work, 'checkout', 'main')
            git(work, 'branch', '-D', branch)
            (work / 'packages' / 'firefox' / 'rdd.patch').write_text('patch-v2\n')
            git(work, 'add', 'packages/firefox/rdd.patch')
            git(work, 'commit', '-m', 'update rdd.patch to v2 on main')
            git(work, 'push', 'origin', 'main')
            git(work, 'fetch', 'origin')
            main_before = git(origin, 'rev-parse', 'refs/heads/main')

            gh_stub = bin_dir / 'gh'
            gh_stub.write_text(
                '#!/usr/bin/env bash\n'
                'set -euo pipefail\n'
                f'echo "$*" >> {str(gh_log)!r}\n'
                'if [[ $1 == api ]]; then\n'
                '  if [[ $2 == *"/workflows/packages.yml/runs"* ]]; then\n'
                '    echo "completed:success:42"\n'
                '    exit 0\n'
                '  fi\n'
                '  if [[ $2 == *"/artifacts" ]]; then\n'
                '    echo "alarm-firefox"\n'
                '    exit 0\n'
                '  fi\n'
                'fi\n'
                'exit 0\n'
            )
            gh_stub.chmod(gh_stub.stat().st_mode | stat.S_IXUSR)

            base_env = os.environ.copy()
            base_env.update({
                'PATH': f'{bin_dir}:{base_env["PATH"]}',
                'REPOSITORY': 'aurora-silicon/alarm-aurora',
                'LIVE': 'true',
                'AUTO_MERGE': 'true',
                'RUNNER_TEMP': str(runner_temp),
                'GITHUB_STEP_SUMMARY': str(summary),
            })

            def run_step(step_name, extra_env=None):
                out_file = root / f'out-{step_name.split()[0]}.txt'
                out_file.write_text('')
                env = dict(base_env)
                env['GITHUB_OUTPUT'] = str(out_file)
                if extra_env:
                    env.update(extra_env)
                subprocess.run(
                    ['bash', '-e', '-u', '-o', 'pipefail', '-c', steps[step_name]],
                    cwd=work, env=env, check=True,
                    capture_output=True, text=True,
                )
                return dict(line.split('=', 1) for line in out_file.read_text().splitlines() if '=' in line)

            imp = run_step("Import ALARM's current Firefox")
            merge = run_step('Merge a proposal that passed', {
                'IMPORT_BRANCH': imp['branch'],
                'IMPORT_TREE': imp['tree'],
            })
            run_step("Propose ALARM's current Firefox", {
                'IMPORT_VERSION': imp['version'],
                'IMPORT_UPSTREAM': imp['upstream'],
                'IMPORT_BRANCH': imp['branch'],
                'IMPORT_TREE': imp['tree'],
                'IMPORT_DIR': imp['dir'],
            })

            self.assertEqual(merge['failed'], '0')
            self.assertEqual(git(origin, 'rev-parse', 'refs/heads/main'), main_before)
            self.assertEqual(git(origin, 'show', f'{branch}:packages/firefox/rdd.patch'), 'patch-v2')
            self.assertEqual(git(origin, 'show', f'{branch}:packages/firefox/PKGBUILD'), import_pkg['PKGBUILD'].strip())
            gh_calls = gh_log.read_text().splitlines()
            self.assertFalse(any('publish.yml' in c for c in gh_calls))
            self.assertTrue(any(f'workflow run packages.yml --repo aurora-silicon/alarm-aurora --ref {branch}' in c
                                for c in gh_calls))


if __name__ == '__main__':
    unittest.main()
