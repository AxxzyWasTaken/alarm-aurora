import hashlib
import importlib.util
import json
from contextlib import chdir
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

sys.dont_write_bytecode = True

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import pkg_provenance  # noqa: E402

_spec = importlib.util.spec_from_file_location('collect_pub_gcp', ROOT / 'scripts/collect-publication-inputs.py')
collect = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(collect)

REPO = 'aurora-silicon/alarm-aurora'
SHA = 'a' * 40


def _run_meta(**overrides):
    base = {
        'id': 4200,
        'head_sha': SHA,
        'head_branch': 'main',
        'workflow_id': pkg_provenance.WORKFLOW_ID,
        'path': pkg_provenance.WORKFLOW,
        'event': 'push',
        'status': 'completed',
        'conclusion': 'success',
        'head_repository': {'full_name': REPO},
    }
    base.update(overrides)
    return base


def _gcp_job(package='mesa-aurora', **overrides):
    base = {
        'id': 9101,
        'run_id': 4200,
        'run_attempt': 1,
        'name': f'build ({package})',
        'status': 'completed',
        'conclusion': 'success',
        'runner_group_name': pkg_provenance.GCP_LABEL,
        'labels': ['self-hosted', 'linux', 'arm64', pkg_provenance.GCP_LABEL],
    }
    base.update(overrides)
    return base


def _attest_json(env, invocation):
    return json.dumps([{
        'verificationResult': {
            'signature': {
                'certificate': {
                    'runnerEnvironment': env,
                    'runInvocationURI': invocation,
                }
            }
        }
    }])


class PkgProvenanceTests(unittest.TestCase):
    def test_gcp_build_invocations_accepts_eligible_heavy_packages(self):
        for pkg in ('mesa-aurora', 'linux-aurora', 'aura', 'alarm-mesa-aurora'):
            bare = pkg.removeprefix('alarm-')
            jobs = [_gcp_job(bare, id=501, run_attempt=2)]
            got = pkg_provenance.gcp_build_invocations(_run_meta(), REPO, pkg, jobs=jobs)
            self.assertEqual(got, {f'https://github.com/{REPO}/actions/runs/4200/attempts/2': 501})

        # workflow_dispatch on main is also eligible.
        got = pkg_provenance.gcp_build_invocations(
            _run_meta(event='workflow_dispatch'), REPO, 'mesa-aurora', jobs=[_gcp_job()])
        self.assertEqual(got, {f'https://github.com/{REPO}/actions/runs/4200/attempts/1': 9101})

    def test_gcp_build_invocations_rejects_ineligible_runs_and_jobs(self):
        bad_runs = [
            {'head_branch': 'feat/x'},
            {'workflow_id': 999999},
            {'path': '.github/workflows/other.yml'},
            {'event': 'pull_request'},
            {'status': 'in_progress'},
            {'conclusion': 'failure'},
            {'head_repository': {'full_name': 'fork/alarm-aurora'}},
            {'id': 0},
        ]
        for overrides in bad_runs:
            with self.subTest(run=overrides):
                self.assertEqual(
                    pkg_provenance.gcp_build_invocations(_run_meta(**overrides), REPO, 'mesa-aurora', jobs=[_gcp_job()]),
                    {},
                )

        self.assertEqual(pkg_provenance.gcp_build_invocations(_run_meta(), 'other/repo', 'mesa-aurora', jobs=[_gcp_job()]), {})
        self.assertEqual(pkg_provenance.gcp_build_invocations(_run_meta(), REPO, 'firstboot', jobs=[_gcp_job('firstboot')]), {})

        bad_jobs = [
            {'runner_group_name': 'Default'},
            {'labels': ['self-hosted', 'arm64']},
            {'name': 'build (aura)'},
            {'run_id': 4201},
            {'status': 'in_progress'},
            {'conclusion': 'failure'},
            {'run_attempt': 0},
            {'id': 0},
        ]
        for overrides in bad_jobs:
            with self.subTest(job=overrides):
                self.assertEqual(
                    pkg_provenance.gcp_build_invocations(_run_meta(), REPO, 'mesa-aurora', jobs=[_gcp_job(**overrides)]),
                    {},
                )

    def test_edge_kernel_requires_pinned_dispatch_and_exact_attempt(self):
        branch = 'edge-staging/test'
        revision = f'refs/heads/{branch}@{SHA}'
        run = _run_meta(head_sha=SHA, head_branch=branch, event='workflow_dispatch', run_attempt=2)
        job = _gcp_job('linux-aurora', run_attempt=2)
        uri = f'https://github.com/{REPO}/actions/runs/4200/attempts/2'

        def eligible(meta=run, pkg='linux-aurora', jobs=(job,), pin=revision):
            return pkg_provenance.gcp_build_invocations(meta, REPO, pkg, jobs=jobs, edge_revision=pin)

        self.assertEqual(eligible(), {uri: 9101})
        for change in ({'head_sha': 'f' * 40}, {'head_branch': 'edge-staging/other'},
                       {'event': 'push'}, {'run_attempt': 1}, {'workflow_id': 1}):
            self.assertEqual(eligible(meta=run | change), {})
        for package in ('mesa-aurora', 'aura', 'mesa-aurora-fex-guest'):
            self.assertEqual(eligible(pkg=package), {})
        for changed in ({'name': 'build (mesa-aurora)'}, {'runner_group_name': 'Default'},
                        {'labels': []}, {'run_id': 1}, {'conclusion': 'failure'}):
            self.assertEqual(eligible(jobs=[job | changed]), {})
        for pin in (None, '', 'refs/heads/' + branch):
            self.assertEqual(eligible(pin=pin), {})
        for env, invocation in [('self-hosted', uri), ('self-hosted', uri[:-1] + '1'),
                                ('github-hosted', uri)]:
            with patch.object(subprocess, 'check_output', return_value=_attest_json(env, invocation)) as out:
                args = (Path('kernel.pkg.tar.zst'), REPO, SHA, eligible())
                if env == 'self-hosted' and invocation == uri:
                    self.assertEqual(pkg_provenance.verify_package(*args, source_ref='refs/heads/' + branch), uri)
                else:
                    with self.assertRaises(ValueError):
                        pkg_provenance.verify_package(*args, source_ref='refs/heads/' + branch)
                cmd = out.call_args.args[0]
                self.assertEqual(cmd[cmd.index('--source-ref') + 1], 'refs/heads/' + branch)
                for option in ('--source-digest', '--signer-digest'):
                    self.assertEqual(cmd[cmd.index(option) + 1], SHA)

    def test_verify_package_hosted_fallback_denies_self_hosted(self):
        pkg = Path('/tmp/mesa-aurora-1-aarch64.pkg.tar.zst')
        with patch.object(subprocess, 'run') as mock_run:
            result = pkg_provenance.verify_package(pkg, REPO, SHA, {})
        self.assertIsNone(result)
        cmd = mock_run.call_args[0][0]
        self.assertIn('--deny-self-hosted-runners', cmd)
        self.assertIn('--limit', cmd)

    def test_verify_package_gcp_accepts_expected_attempt_and_rejects_forged(self):
        pkg = Path('/tmp/mesa-aurora-1-aarch64.pkg.tar.zst')
        uri = f'https://github.com/{REPO}/actions/runs/4200/attempts/1'
        invocations = {uri: 9101}

        with patch.object(subprocess, 'check_output', return_value=_attest_json('self-hosted', uri)) as mock_out:
            self.assertEqual(pkg_provenance.verify_package(pkg, REPO, SHA, invocations), uri)
        cmd = mock_out.call_args[0][0]
        self.assertNotIn('--deny-self-hosted-runners', cmd)
        self.assertIn('--source-ref', cmd)
        self.assertIn('refs/heads/main', cmd)
        self.assertIn('--signer-digest', cmd)

        # Hosted fallback attestation when GCP invocations exist is also valid (returns None).
        with patch.object(subprocess, 'check_output', return_value=_attest_json('github-hosted', uri)):
            self.assertIsNone(pkg_provenance.verify_package(pkg, REPO, SHA, invocations))

        # Wrong attempt / forged self-hosted URI is rejected.
        wrong_uri = f'https://github.com/{REPO}/actions/runs/4200/attempts/2'
        with patch.object(subprocess, 'check_output', return_value=_attest_json('self-hosted', wrong_uri)):
            with self.assertRaisesRegex(ValueError, 'no attestation from the expected Aurora GCP runner job'):
                pkg_provenance.verify_package(pkg, REPO, SHA, invocations)

    def test_verify_package_worker_threads_isolate_xdg_cache_home(self):
        import concurrent.futures
        import os

        pkg = Path('/tmp/mesa-aurora-1-aarch64.pkg.tar.zst')
        with tempfile.TemporaryDirectory() as tmp:
            seed = Path(tmp) / 'seed-cache'
            root_file = seed / 'gh' / '.sigstore' / 'root' / 'root.json'
            root_file.parent.mkdir(parents=True)
            root_file.write_text('{"signed": true}')
            seen_caches = []
            seen_seeded = []
            main_env_seen = []

            def fake_run(cmd, **kwargs):
                env = kwargs.get('env')
                if env is None:
                    main_env_seen.append(None)
                else:
                    cache = env['XDG_CACHE_HOME']
                    seen_caches.append(cache)
                    seen_seeded.append((Path(cache) / 'gh' / '.sigstore' / 'root' / 'root.json').read_text())

            with patch.dict(os.environ, {'XDG_CACHE_HOME': str(seed)}), \
                    patch.object(subprocess, 'run', side_effect=fake_run):
                pkg_provenance.verify_package(pkg, REPO, SHA, {})
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    # Use a barrier so two distinct worker threads run concurrently.
                    import threading
                    barrier = threading.Barrier(2)

                    def worker(_):
                        barrier.wait(timeout=5)
                        pkg_provenance.verify_package(pkg, REPO, SHA, {})

                    list(pool.map(worker, range(2)))

            self.assertEqual(main_env_seen, [None])
            self.assertEqual(len(seen_caches), 2)
            self.assertEqual(len(set(seen_caches)), 2)
            self.assertNotIn(str(seed), seen_caches)
            self.assertEqual(seen_seeded, ['{"signed": true}', '{"signed": true}'])

    def test_verified_gcp_receipt_validates_digests_attempt_and_consistency(self):
        uri = f'https://github.com/{REPO}/actions/runs/4200/attempts/1'
        manifest = {
            'mesa-aurora-1-aarch64.pkg.tar.zst': {'sha256': '1' * 64},
            'vulkan-aurora-1-aarch64.pkg.tar.zst': {'sha256': '2' * 64},
        }
        entry = {
            'name': 'alarm-mesa-aurora',
            'packages': list(manifest),
            'gcp_provenance': {
                'schema': 1,
                'source_sha': SHA,
                'run_id': 4200,
                'packages': {
                    'mesa-aurora-1-aarch64.pkg.tar.zst': {'sha256': '1' * 64, 'invocation_uri': uri, 'job_id': 9101},
                    'vulkan-aurora-1-aarch64.pkg.tar.zst': {'sha256': '2' * 64, 'invocation_uri': uri, 'job_id': 9101},
                },
            },
        }
        jobs = [_gcp_job('mesa-aurora', id=9101, run_attempt=1), _gcp_job('mesa-aurora', id=9102, run_attempt=2)]
        self.assertTrue(pkg_provenance.verified_gcp_receipt(entry, _run_meta(), REPO, manifest, jobs=jobs))

        # Digest mismatch rejected.
        bad_digest = json.loads(json.dumps(entry))
        bad_digest['gcp_provenance']['packages']['mesa-aurora-1-aarch64.pkg.tar.zst']['sha256'] = 'f' * 64
        self.assertFalse(pkg_provenance.verified_gcp_receipt(bad_digest, _run_meta(), REPO, manifest, jobs=jobs))

        # Wrong job_id rejected.
        bad_job = json.loads(json.dumps(entry))
        bad_job['gcp_provenance']['packages']['mesa-aurora-1-aarch64.pkg.tar.zst']['job_id'] = 9999
        self.assertFalse(pkg_provenance.verified_gcp_receipt(bad_job, _run_meta(), REPO, manifest, jobs=jobs))

        # Mixed attempts across split packages rejected.
        mixed = json.loads(json.dumps(entry))
        mixed['gcp_provenance']['packages']['vulkan-aurora-1-aarch64.pkg.tar.zst'].update(
            {'invocation_uri': f'https://github.com/{REPO}/actions/runs/4200/attempts/2', 'job_id': 9102})
        self.assertFalse(pkg_provenance.verified_gcp_receipt(mixed, _run_meta(), REPO, manifest, jobs=jobs))


class CollectPlanGcpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'repo'
        self.root.mkdir()
        for path in collect.SHARED:
            file = self.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            content = 'actions/attest-build-provenance\n' if path.endswith('packages.yml') else 'shared\n'
            file.write_text(content)
        recipe = self.root / 'packages/mesa-aurora/PKGBUILD'
        recipe.parent.mkdir(parents=True)
        recipe.write_text('pkgver=1\n')
        (self.root / 'sources.json').write_text(json.dumps({'mesa-aurora': {'commit': 'b' * 40}}))
        subprocess.run(['git', '-C', str(self.root), 'init', '-q'], check=True)
        subprocess.run(['git', '-C', str(self.root), 'add', '.'], check=True)
        subprocess.run(['git', '-C', str(self.root), '-c', 'user.name=t', '-c', 'user.email=t@example.org',
                        'commit', '-qm', 'fixture'], check=True)
        self.head = subprocess.check_output(['git', '-C', str(self.root), 'rev-parse', 'HEAD'], text=True).strip()

    def test_collect_plan_records_gcp_provenance_for_fresh_build(self):
        archive = Path(self.temp.name) / 'mesa.zip'
        with zipfile.ZipFile(archive, 'w') as z:
            z.writestr('out/packages/mesa-aurora-1-aarch64.pkg.tar.zst', b'mesa')
            z.writestr('out/packages/vulkan-aurora-1-aarch64.pkg.tar.zst', b'vulkan')
        digest = 'sha256:' + hashlib.sha256(archive.read_bytes()).hexdigest()
        plan = {
            'schema': 1,
            'action': 'publish',
            'missing': [],
            'head': self.head,
            'base_release': None,
            'recipes': {
                'alarm-mesa-aurora': {
                    'run': 4200,
                    'head_sha': self.head,
                    'artifact': 701,
                    'digest': digest,
                }
            },
        }
        uri = f'https://github.com/{REPO}/actions/runs/4200/attempts/1'
        run_meta = _run_meta(head_sha=self.head)
        artifact_meta = {'id': 701, 'name': 'alarm-mesa-aurora', 'expired': False,
                         'digest': digest, 'workflow_run': {'id': 4200}}
        original_run = subprocess.run

        def fake_run(args, **kwargs):
            if args[:2] == ['gh', 'api'] and args[2].endswith('/zip'):
                kwargs['stdout'].write(archive.read_bytes())
                return subprocess.CompletedProcess(args, 0)
            return original_run(args, **kwargs)

        def fake_gh_json(route):
            return run_meta if '/actions/runs/' in route else artifact_meta

        original_check_output = subprocess.check_output

        def fake_check_output(args, **kwargs):
            if args[:3] == ['gh', 'attestation', 'verify']:
                return _attest_json('self-hosted', uri)
            return original_check_output(args, **kwargs)

        with chdir(self.temp.name), \
                patch.object(collect, 'gh_json', side_effect=fake_gh_json), \
                patch.object(pkg_provenance.lib, 'gh_api', return_value=[{'jobs': [_gcp_job('mesa-aurora')]}]), \
                patch.object(subprocess, 'run', side_effect=fake_run), \
                patch.object(subprocess, 'check_output', side_effect=fake_check_output):
            collect.collect_plan(self.root, plan, REPO, Path(self.temp.name) / 'out')

        record = json.loads((Path(self.temp.name) / 'publication-inputs.json').read_text())
        gcp = record['artifacts'][0]['gcp_provenance']
        self.assertEqual(gcp['run_id'], 4200)
        self.assertEqual(gcp['source_sha'], self.head)
        self.assertEqual(gcp['packages']['mesa-aurora-1-aarch64.pkg.tar.zst']['job_id'], 9101)
        self.assertEqual(gcp['packages']['vulkan-aurora-1-aarch64.pkg.tar.zst']['invocation_uri'], uri)


class WorkflowGcpWiringTests(unittest.TestCase):
    def test_namespace_builds_use_signed_root_and_require_exact_assignment(self):
        workflow = (ROOT / '.github/workflows/packages.yml').read_text()
        self.assertNotIn('aurora-gcp-arm64', workflow)
        self.assertNotIn('runner.environment', workflow)
        self.assertIn('namespace-profile-linux-arm64-8x16', workflow)
        self.assertEqual(workflow.count("vars.AURORA_NAMESPACE_ALARM_ARM64 == 'on'"), 1)
        # Firefox needs swap, which Namespace machines refuse.
        self.assertRegex(workflow, r"AURORA_NAMESPACE_ALARM_ARM64 == 'on' &&\s+matrix\.package != 'firefox' &&")
        self.assertIn("github.event.pull_request.head.repo.full_name == github.repository", workflow)
        self.assertIn('bash scripts/ci-build-package', workflow)
        self.assertIn('cache/base', workflow)

        def verify(pkg='linux-aurora', **kwargs):
            return pkg_provenance.gcp_build_invocations(_run_meta(), REPO, pkg, **kwargs)

        managed = _gcp_job('linux-aurora') | {
            'runner_group_name': 'Default', 'runner_group_id': 1, 'runner_name': 'nsc-runner-example',
            'labels': ['namespace-profile-linux-arm64-8x16'],
        }
        self.assertTrue(verify(jobs=[managed]))
        for delta in ({'labels': ['self-hosted']}, {'labels': ['namespace-profile-linux-amd64-build']},
                      {'runner_group_id': 2}, {'runner_group_name': 'other'},
                      {'runner_name': 'unrecognized'}, {'conclusion': 'failure'}, {'run_id': 0}):
            self.assertFalse(verify(jobs=[managed | delta]))

        # Only Mesa builds on the 32-vCPU size; the kernel did before the shared build.
        big = managed | {'labels': ['nscloud-ubuntu-24.04-arm64-32x64']}
        self.assertEqual(workflow.count(big['labels'][0]), 1)
        self.assertIn(f"(matrix.package == 'mesa-aurora' && '{big['labels'][0]}' || ", workflow)
        self.assertTrue(verify(jobs=[big]))
        for delta in ({'labels': [*big['labels'], 'self-hosted']}, {'labels': []}, {'runner_group_id': 2},
                      {'runner_group_name': 'other'}, {'runner_name': 'unrecognized'}, {'conclusion': 'failure'}):
            self.assertFalse(verify(jobs=[big | delta]))
        self.assertTrue(verify('mesa-aurora', jobs=[big | {'name': 'build (mesa-aurora)'}]))
        for other in ('aurora-cec', 'mesa-aurora-fex-guest'):
            self.assertFalse(verify(other, jobs=[big | {'name': f'build ({other})'}]))

        # Non-GCP arm64 packages (e.g. aurora-cec) and amd64 packages routed to
        # Namespace in packages.yml must each require their matching profile label.
        cec_job = managed | {'name': 'build (aurora-cec)'}
        self.assertTrue(verify('aurora-cec', jobs=[cec_job]))
        self.assertFalse(verify('aurora-cec', jobs=[cec_job | {'labels': ['namespace-profile-linux-amd64-build']}]))
        self.assertFalse(verify('aurora-cec', jobs=[_gcp_job('aurora-cec')]))

        for amd64_pkg in ('mesa-aurora-fex-guest', 'aurora-flatpak-gl-x86_64'):
            amd64_job = managed | {
                'name': f'build ({amd64_pkg})',
                'labels': ['namespace-profile-linux-amd64-build'],
            }
            self.assertTrue(verify(amd64_pkg, jobs=[amd64_job]))
            self.assertFalse(verify(amd64_pkg, jobs=[amd64_job | {'labels': ['namespace-profile-linux-arm64-8x16']}]))
            self.assertFalse(verify(amd64_pkg, jobs=[_gcp_job(amd64_pkg)]))

        # Ubicloud arm64 jobs: Default group, exactly one size label, runner id name.
        self.assertIn("vars.AURORA_UBICLOUD_ARM64 == 'on'", workflow)
        ubicloud = managed | {'runner_name': 'gr' + 'a1' * 12, 'labels': ['ubicloud-standard-30-arm']}
        self.assertTrue(verify(jobs=[ubicloud]))
        self.assertTrue(verify('aurora-cec', jobs=[ubicloud | {'name': 'build (aurora-cec)',
                                                              'labels': ['ubicloud-standard-16-arm']}]))
        for delta in ({'labels': ['ubicloud-standard-30-arm', 'self-hosted']}, {'labels': ['ubicloud-standard-30']},
                      {'runner_group_id': 2}, {'runner_group_name': 'other'}, {'runner_name': 'gr' + 'a1' * 11},
                      {'runner_name': 'GR' + 'A1' * 12}, {'runner_name': 'nsc-runner-example'},
                      {'runner_name': None}, {'conclusion': 'failure'}):
            self.assertFalse(verify(jobs=[ubicloud | delta]))
        self.assertFalse(verify('mesa-aurora-fex-guest', jobs=[ubicloud | {'name': 'build (mesa-aurora-fex-guest)'}]))


if __name__ == '__main__':
    unittest.main()
