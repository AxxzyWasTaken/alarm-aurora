"""main takes over a pull request's packages only when they are provably the same build."""
import datetime
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('reuse_pr_build', ROOT / 'scripts/reuse-pr-build.py')
reuse = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reuse)
REPO = 'aurora-silicon/alarm-aurora'
RUN = 500


class ReuseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'repo'
        recipe = self.root / 'packages/libinput/PKGBUILD'
        recipe.parent.mkdir(parents=True)
        recipe.write_text('pkgname=libinput\n')
        self.git('init', '-q', '-b', 'main')
        self.base = self.commit('base')
        recipe.write_text('pkgname=libinput\npkgrel=2\n')
        self.head = self.commit('change')
        tree = self.git('rev-parse', 'HEAD^{tree}')
        # GitHub's test merge and the merge on main: two commits, one tree.
        self.test_merge = self.git('commit-tree', tree, '-p', self.base, '-p', self.head, '-m', 'test merge')
        self.merge = self.git('commit-tree', tree, '-p', self.base, '-p', self.head, '-m', 'merge')
        self.git('reset', '-q', '--hard', self.merge)
        self.out = Path(temporary.name) / 'out'
        self.files = {'libinput-1-2-aarch64.pkg.tar.xz': b'binary', 'libinput-doc-1:1-2-any.pkg.tar.xz': b'docs'}
        repository = {'full_name': REPO}
        self.pull = {'number': 7, 'merged_at': '2026-12-22T00:00:00Z', 'merge_commit_sha': self.merge,
                     'base': {'ref': 'main', 'repo': repository}, 'head': {'sha': self.head, 'repo': repository}}
        self.run_data = {'id': RUN, 'head_sha': self.head, 'event': 'pull_request', 'path': reuse.WORKFLOW,
                         'status': 'completed', 'conclusion': 'success', 'head_repository': repository,
                         'created_at': self.ago(hours=23)}
        self.certificate = {
            'sourceRepositoryRef': 'refs/pull/7/merge', 'githubWorkflowTrigger': 'pull_request',
            'runInvocationURI': f'https://github.com/{REPO}/actions/runs/{RUN}/attempts/1',
            'sourceRepositoryDigest': self.test_merge, 'buildSignerDigest': self.test_merge}
        self.digest = None
        self.calls = []

    @staticmethod
    def ago(**delta):
        time = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(**delta)
        return time.strftime('%Y-%m-%dT%H:%M:%SZ')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), '-c', 'user.name=Fixture',
                                        '-c', 'user.email=fixture@example.invalid', *args], text=True).strip()

    def commit(self, message):
        self.git('add', '.')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def gh(self, *args, binary=False):
        if args[0] == 'attestation':
            self.assertEqual(args[1], 'verify')
            self.assertIn('--bundle', args)
            self.assertIn('--signer-workflow', args)
            self.assertEqual(args[args.index('--source-ref') + 1], 'refs/pull/7/merge')
            if self.certificate is None:
                raise subprocess.CalledProcessError(1, args)
            return json.dumps([{'verificationResult': {'signature': {'certificate': self.certificate}}}])
        self.calls.append(args)
        if binary:
            return self.archive
        route = args[1]
        if route.endswith('/pulls'):
            return json.dumps([self.pull])
        if '/runs?event=pull_request' in route:
            return json.dumps({'workflow_runs': [self.run_data]})
        self.assertIn(f'/runs/{RUN}/artifacts?per_page=100&page=1', route)
        return json.dumps({'artifacts': [
            {'id': 9, 'name': 'alarm-libinput', 'expired': False, 'digest': self.digest},
            {'id': 8, 'name': 'alarm-libinput', 'expired': False, 'digest': 'sha256:older'}]})

    def attestation(self, path, repository, target):
        self.calls.append(('attestation', 'download', path.name))
        return target / 'bundle.jsonl'

    def attempt(self, package='libinput'):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('build.log', 'log')
            for name, data in self.files.items():
                archive.writestr('out/packages/' + name, data)
        self.archive = stream.getvalue()
        self.digest = self.digest or 'sha256:' + hashlib.sha256(self.archive).hexdigest()
        real = reuse.git

        def git(root, *args):
            # The test merge is already in the fixture; there is nothing to fetch.
            return '' if args[0] == 'fetch' else real(root, *args)
        with mock.patch.object(reuse, 'ROOT', self.root), mock.patch.object(reuse, 'gh', self.gh), \
                mock.patch.object(reuse, 'git', git), mock.patch.object(reuse, 'attestation', self.attestation):
            source = json.dumps(reuse.find(REPO, self.merge))
            return reuse.reuse(REPO, self.merge, source, package, self.out)

    def refused(self, reason, **arguments):
        with self.assertRaisesRegex(reuse.NotReusable, reason):
            self.attempt(**arguments)
        self.assertFalse(self.out.exists())

    def test_each_package_makes_two_api_calls(self):
        # The repository's jobs share about 1,000 calls an hour; a full build has 90 packages.
        self.attempt()
        find = [args for args in self.calls if args[0] == 'api' and not args[1].endswith('/zip')]
        self.assertEqual(len(find), 3)
        self.assertEqual(len(self.calls) - len(find), 2)

    def test_a_commit_without_a_pull_request_build_is_refused(self):
        for source in ('', '{}'):
            with mock.patch.object(reuse, 'ROOT', self.root), self.assertRaises((reuse.NotReusable, KeyError)):
                reuse.reuse(REPO, self.merge, source, 'libinput', self.out)
        self.assertFalse(self.out.exists())

    def test_the_same_tree_is_reused(self):
        self.attempt()
        self.assertEqual({path.name: path.read_bytes() for path in (self.out / 'packages').iterdir()}, self.files)

    def test_main_that_moved_since_the_pull_request_was_built_is_refused(self):
        # Another recipe changed, not this one: libinput could build against it.
        (self.root / 'other').write_text('moved')
        self.merge = self.pull['merge_commit_sha'] = self.commit('main moved')
        self.refused('main changed')

    def test_a_package_with_a_compiler_cache_is_refused(self):
        self.refused('compiler cache', package='mesa-aurora')

    def test_a_fork_is_refused(self):
        self.pull['head']['repo'] = {'full_name': 'someone/alarm-aurora'}
        self.refused('not the merge of a pull request')

    def test_a_commit_that_is_not_the_merge_is_refused(self):
        self.pull['merge_commit_sha'] = self.base
        self.refused('not the merge of a pull request')

    def test_only_a_successful_pull_request_run_of_the_final_head_counts(self):
        for change in ({'conclusion': 'failure'}, {'event': 'workflow_dispatch'}, {'head_sha': self.base},
                       {'path': '.github/workflows/other.yml'}):
            with self.subTest(change=change):
                good, self.run_data = self.run_data, {**self.run_data, **change}
                self.refused('no successful build')
                self.run_data = good

    def test_an_attestation_of_another_run_or_event_is_refused(self):
        for change in ({'runInvocationURI': f'https://github.com/{REPO}/actions/runs/{RUN}1/attempts/1'},
                       {'githubWorkflowTrigger': 'workflow_dispatch'},
                       {'sourceRepositoryRef': 'refs/heads/main'},
                       {'buildSignerDigest': self.base}):
            with self.subTest(change=change):
                good, self.certificate = self.certificate, {**self.certificate, **change}
                self.refused('no attestation')
                self.certificate = good

    def test_a_build_older_than_a_day_is_refused(self):
        self.run_data['created_at'] = self.ago(hours=25)
        self.refused('more than a day old')

    def test_a_missing_attestation_is_refused(self):
        self.certificate = None
        self.refused('no attestation')

    def test_every_package_file_needs_the_attestation(self):
        real, seen = self.gh, []

        def gh(*args, binary=False):
            if args[0] == 'attestation':
                seen.append(Path(args[2]).name)
                if len(seen) == 2:
                    raise subprocess.CalledProcessError(1, args)
            return real(*args, binary=binary)
        self.gh = gh
        self.refused('no attestation')
        self.assertEqual(len(seen), 2)

    def test_an_artifact_without_a_package_is_refused(self):
        self.files = {}
        self.refused('no package')

    def test_an_artifact_that_does_not_match_its_digest_is_refused(self):
        self.digest = 'sha256:' + '0' * 64
        self.refused('does not match its digest')


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        text = (ROOT / '.github/workflows/packages.yml').read_text()
        steps = text.split('package: ${{ fromJSON(needs.metadata.outputs.packages) }}\n    steps:\n', 1)[1]
        self.steps = ('\n' + steps).split('\n      - ')[1:]

    def step(self, marker):
        step, = [step for step in self.steps if marker in step]
        return step

    def test_only_a_push_to_main_reuses_and_a_refusal_never_fails_the_job(self):
        step = self.step('id: reuse\n')
        self.assertIn("if: github.event_name == 'push' && github.ref == 'refs/heads/main'\n",
                      step)
        self.assertIn('continue-on-error: true\n', step)

    def test_every_build_step_is_skipped_only_after_a_reuse(self):
        builds = [step for step in self.steps if step.startswith('name: Build ')]
        self.assertEqual(len(builds), 4)
        for step in builds:
            self.assertIn("\n        if: steps.reuse.outputs.reused != 'true' && matrix.package ", step)

    def test_every_package_with_a_compiler_cache_is_excluded(self):
        condition, = [line for line in self.step('id: ccache\n').splitlines() if line.strip().startswith('if:')]
        cached = json.loads(re.search(r"fromJSON\('(\[[^']+\])'\), matrix\.package", condition).group(1))
        self.assertEqual(set(cached), reuse.COMPILER_CACHE)

    def test_a_failed_attestation_fails_main_but_not_a_pull_request(self):
        self.assertIn("continue-on-error: ${{ github.event_name == 'pull_request' }}\n",
                      self.step('attest-build-provenance'))

    def test_a_fork_does_not_try_to_attest(self):
        self.assertIn('head.repo.full_name == github.repository', self.step('attest-build-provenance'))


if __name__ == '__main__':
    unittest.main()
