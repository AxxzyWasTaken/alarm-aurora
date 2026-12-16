"""Authenticate native ALARM packages before signing and verify their recorded GCP producer."""
import json
import re
import subprocess
import sys

sys.dont_write_bytecode = True

import updatelib as lib

WORKFLOW = '.github/workflows/packages.yml'
WORKFLOW_ID = 388352247
GCP_LABEL = 'aurora-gcp-arm64'
GCP_PACKAGES = frozenset({'aura', 'linux-aurora', 'mesa-aurora'})
NAMESPACE_ARM64_LABEL = 'namespace-profile-linux-arm64-8x16'
NAMESPACE_AMD64_LABEL = 'namespace-profile-linux-amd64-build'
NAMESPACE_AMD64_PACKAGES = frozenset({'mesa-aurora-fex-guest', 'aurora-flatpak-gl-x86_64'})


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
    expected_ns_label = (NAMESPACE_AMD64_LABEL if pkg in NAMESPACE_AMD64_PACKAGES
                         else NAMESPACE_ARM64_LABEL)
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
                 and job.get('labels') == [expected_ns_label]
                 and (job.get('runner_name') or '').startswith('nsc-runner-')))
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
    if not gcp_invocations:
        subprocess.run([*command, '--deny-self-hosted-runners'], check=True, stdout=subprocess.DEVNULL)
        return None
    verified = subprocess.check_output([*command, '--source-ref', source_ref,
                                        '--signer-digest', commit, '--format', 'json'], text=True)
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
