"""Authenticate native ALARM packages before signing and verify their recorded GCP producer."""
import atexit
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

sys.dont_write_bytecode = True

import updatelib as lib

WORKFLOW = '.github/workflows/packages.yml'
WORKFLOW_ID = 388352247
GCP_LABEL = 'aurora-gcp-arm64'
GCP_PACKAGES = frozenset({'aura', 'linux-aurora', 'mesa-aurora'})
NAMESPACE_ARM64_LABEL = 'namespace-profile-linux-arm64-8x16'
# Mesa uses the 32-vCPU size when Ubicloud is switched off. The kernel did until
# aurora-silicon/linux built it once for every distribution. Both sizes stay valid
# for the packages in older snapshots.
NAMESPACE_KERNEL_LABEL = 'nscloud-ubuntu-24.04-arm64-32x64'
NAMESPACE_LARGE_PACKAGES = frozenset({'linux-aurora', 'mesa-aurora'})
NAMESPACE_AMD64_LABEL = 'namespace-profile-linux-amd64-build'
NAMESPACE_AMD64_PACKAGES = frozenset({'mesa-aurora-fex-guest', 'aurora-flatpak-gl-x86_64'})
# Ubicloud registers one just-in-time runner per job in the repository's
# Default group, named after its runner id and labelled with the requested size.
UBICLOUD_ARM64_LABELS = frozenset({'ubicloud-standard-16-arm', 'ubicloud-standard-30-arm'})
UBICLOUD_RUNNER = re.compile(r'gr[0-9a-z]{24}')

_THREAD_CACHE = threading.local()
_CACHE_LOCK = threading.Lock()
_TEMP_CACHES = []


def _cleanup_temp_caches():
    with _CACHE_LOCK:
        caches = list(_TEMP_CACHES)
        _TEMP_CACHES.clear()
    for temp_dir in caches:
        temp_dir.cleanup()


atexit.register(_cleanup_temp_caches)


def _gh_verify_env():
    """Return an isolated per-thread XDG_CACHE_HOME env for worker threads.

    gh attestation verify initializes and updates sigstore-go's TUF cache under
    $XDG_CACHE_HOME/gh/.sigstore/root without inter-process locking; concurrent
    verifications sharing one cache race and fail to initialize the public-good
    Sigstore verifier. Main-thread calls use the inherited environment so the
    first serial verification warms the cache once and worker threads clone it.
    """
    if threading.current_thread() is threading.main_thread():
        return None
    cache_dir = getattr(_THREAD_CACHE, 'dir', None)
    if cache_dir is None or not Path(cache_dir).is_dir():
        temp_dir = tempfile.TemporaryDirectory(prefix='aurora-gh-cache-')
        with _CACHE_LOCK:
            _TEMP_CACHES.append(temp_dir)
        cache_dir = temp_dir.name
        seed_base = Path(os.environ.get('XDG_CACHE_HOME') or (Path.home() / '.cache'))
        seed_sigstore = seed_base / 'gh' / '.sigstore'
        if seed_sigstore.is_dir():
            target = Path(cache_dir) / 'gh' / '.sigstore'
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(seed_sigstore, target, dirs_exist_ok=True)
        _THREAD_CACHE.dir = cache_dir
    env = os.environ.copy()
    env['XDG_CACHE_HOME'] = cache_dir
    return env


def _package_name(name):
    return name.removeprefix('alarm-') if isinstance(name, str) else ''


def attests(root, commit):
    """Whether the build workflow at `commit` records provenance attestations."""
    workflow = subprocess.run(['git', '-C', str(root), 'show', f'{commit}:{WORKFLOW}'],
                              capture_output=True, text=True)
    return 'actions/attest-build-provenance' in workflow.stdout


def gcp_build_invocations(metadata, repository, package, *, jobs=None, api=None, edge_revision=None):
    """Return signed invocation URIs mapped to successful, eligible GitHub job IDs."""
    pkg = _package_name(package)
    run = metadata.get('id')
    # Testing calls this without an Edge revision and trusts only main.
    branch = metadata.get('head_branch') or ''
    sha = metadata.get('head_sha') or ''
    staging = edge_revision is not None
    if staging:
        if (pkg != 'linux-aurora' or not branch.startswith('edge-staging/')
                or not re.fullmatch('[0-9a-f]{40}', sha)
                or edge_revision != f'refs/heads/{branch}@{sha}'
                or metadata.get('event') != 'workflow_dispatch'
                or type(metadata.get('run_attempt')) is not int or metadata['run_attempt'] <= 0):
            return {}
    elif branch != 'main':
        return {}
    if (repository != 'aurora-silicon/alarm-aurora' or not pkg
            or type(run) is not int or run <= 0
            or metadata.get('workflow_id') != WORKFLOW_ID or metadata.get('path') != WORKFLOW
            or metadata.get('event') not in ('push', 'workflow_dispatch')
            or metadata.get('status') != 'completed' or metadata.get('conclusion') != 'success'
            or (metadata.get('head_repository') or {}).get('full_name') != repository):
        return {}
    if jobs is None:
        fetch = api or lib.gh_api
        route = (f'attempts/{metadata["run_attempt"]}/jobs?per_page=100' if staging
                 else 'jobs?filter=all&per_page=100')
        pages = fetch(f'repos/{repository}/actions/runs/{run}/{route}', paginate=True)
        jobs = (job for page in pages for job in page['jobs'])
    job_name = f'build ({pkg})'
    ns_labels = [NAMESPACE_AMD64_LABEL if pkg in NAMESPACE_AMD64_PACKAGES else NAMESPACE_ARM64_LABEL]
    if pkg in NAMESPACE_LARGE_PACKAGES:
        ns_labels.append(NAMESPACE_KERNEL_LABEL)
    return {
        f'https://github.com/{repository}/actions/runs/{run}/attempts/{job["run_attempt"]}': job['id']
        for job in jobs
        if job.get('name') == job_name and job.get('run_id') == run
        and (not staging or job.get('run_attempt') == metadata['run_attempt'])
        and job.get('status') == 'completed' and job.get('conclusion') == 'success'
        # Keep the existing receipt schema for carried snapshots. A new
        # profile must match GitHub's exact assignment as well as the job.
        and ((pkg in GCP_PACKAGES and job.get('runner_group_name') == GCP_LABEL
              and GCP_LABEL in (job.get('labels') or ()))
             or (not staging
                 and job.get('runner_group_name') == 'Default' and job.get('runner_group_id') == 1
                 and len(job.get('labels') or ()) == 1 and job['labels'][0] in ns_labels
                 and (job.get('runner_name') or '').startswith('nsc-runner-'))
             or (not staging and pkg not in NAMESPACE_AMD64_PACKAGES
                 and job.get('runner_group_name') == 'Default' and job.get('runner_group_id') == 1
                 and len(job.get('labels') or ()) == 1 and job['labels'][0] in UBICLOUD_ARM64_LABELS
                 and UBICLOUD_RUNNER.fullmatch(job.get('runner_name') or '') is not None))
        and type(job.get('run_attempt')) is int and job['run_attempt'] > 0
        and type(job.get('id')) is int and job['id'] > 0
    }


def verify_package(path, repository, commit, gcp_invocations=None, *, source_ref='refs/heads/main'):
    """Return the attested managed runner invocation, or None for a verified hosted package."""
    # Every snapshot re-attests the packages it carries, so a long-lived package
    # collects more attestations than gh's default 30, and the build's own one,
    # the oldest, would be left out of the search.
    command = ['gh', 'attestation', 'verify', str(path), '--repo', repository,
               '--signer-workflow', f'{repository}/{WORKFLOW}', '--source-digest', commit,
               '--limit', '1000']
    kwargs = {}
    env = _gh_verify_env()
    if env is not None:
        kwargs['env'] = env
    if not gcp_invocations:
        subprocess.run([*command, '--deny-self-hosted-runners'], check=True, stdout=subprocess.DEVNULL, **kwargs)
        return None
    verified = subprocess.check_output([*command, '--source-ref', source_ref,
                                        '--signer-digest', commit, '--format', 'json'], text=True, **kwargs)
    hosted = False
    for entry in json.loads(verified):
        certificate = entry['verificationResult']['signature']['certificate']
        env = certificate.get('runnerEnvironment')
        invocation = certificate.get('runInvocationURI')
        if env == 'self-hosted' and invocation in gcp_invocations:
            return invocation
        if env == 'github-hosted' and source_ref == 'refs/heads/main':
            hosted = True
    if hosted:
        return None
    raise ValueError(f'{path.name}: no attestation from the expected Aurora GCP runner job')


def verified_gcp_receipt(entry, metadata, repository, manifest, *, jobs=None, api=None):
    """Validate GCP evidence in a carried recipe from an already authenticated Testing snapshot."""
    evidence = entry.get('gcp_provenance')
    if not isinstance(evidence, dict) or evidence.get('schema') != 1:
        return False
    if evidence.get('source_sha') != metadata.get('head_sha') or evidence.get('run_id') != metadata.get('id'):
        return False
    invocations = gcp_build_invocations(metadata, repository, entry.get('name', ''), jobs=jobs, api=api)
    packages = entry.get('packages')
    records = evidence.get('packages')
    if (not invocations or not isinstance(packages, list) or not packages
            or not isinstance(records, dict) or set(records) != set(packages)):
        return False
    if not all(
        isinstance(record, dict)
        and name in manifest
        and record.get('sha256') == manifest[name].get('sha256')
        and isinstance(record.get('invocation_uri'), str)
        and record['invocation_uri'] in invocations
        and record.get('job_id') == invocations[record['invocation_uri']]
        for name, record in records.items()
    ):
        return False
    return len({record['invocation_uri'] for record in records.values()}) == 1
