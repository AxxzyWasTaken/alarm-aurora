"""Verify compiler cache and nproc parallelism wiring."""
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

try:
    import yaml
except ImportError:  # pragma: no cover - optional on minimal CI runners
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
CI_BUILD = ROOT / 'scripts/ci-build-package'
WORKFLOW = ROOT / '.github/workflows/packages.yml'
CACHE_SHA = '0057852bfaa89a56745cba8c7296529d2fc39830'


class BuildCacheTests(unittest.TestCase):
    def test_ci_build_package_forwards_jobs_and_ccache(self):
        text = CI_BUILD.read_text()
        self.assertIn('jobs="${OMARCHY_BUILD_JOBS:-${AURORA_BUILD_JOBS:-$(nproc)}}"', text)
        self.assertIn('Package build parallelism: $jobs jobs (nproc=$(nproc))', text)
        self.assertIn('chown -R builder:builder "$CCACHE_DIR"', text)
        self.assertIn('chmod -R u+rwX "$CCACHE_DIR"', text)
        for var in (
            'OMARCHY_BUILD_JOBS=$jobs',
            'MAKEFLAGS=-j$jobs',
            'CCACHE_DIR=$CCACHE_DIR',
            'CCACHE_MAXSIZE=',
            'CCACHE_COMPRESSION=',
            'CCACHE_COMPRESSIONLEVEL=',
            'CCACHE_COMPILERCHECK=',
            'CCACHE_NOHASHDIR=',
            'CCACHE_BASEDIR=/tmp/package-build/src',
            'CCACHE_SLOPPINESS=',
        ):
            self.assertIn(var, text)
        self.assertIn('runuser -u builder -- env "${build_env[@]}" ccache --zero-stats', text)
        self.assertIn('runuser -u builder -- env "${build_env[@]}" makepkg --syncdeps --noconfirm', text)
        self.assertIn('runuser -u builder -- env "${build_env[@]}" ccache --show-stats', text)

    def test_packages_workflow_wires_nproc_and_main_only_ccache(self):
        text = WORKFLOW.read_text()
        self.assertIn(f'actions/cache/restore@{CACHE_SHA}', text)
        self.assertIn(f'actions/cache/save@{CACHE_SHA}', text)
        key = "alarm-ccache-v1-${{ matrix.package }}-${{ runner.arch }}-${{ hashFiles(format('packages/{0}/**', matrix.package), 'images/base.json') }}"
        self.assertEqual(text.count(f'key: {key}'), 2)
        self.assertIn('alarm-ccache-v1-${{ matrix.package }}-${{ runner.arch }}-\n', text)
        self.assertIn("success() && steps.ccache.outcome == 'success' &&", text)
        self.assertIn("steps.ccache.outputs.cache-hit != 'true'", text)
        self.assertIn("github.ref == 'refs/heads/main' && github.event_name != 'pull_request'", text)
        self.assertIn('mesa-aurora) ccache_size=2G ;;', text)
        self.assertIn('-e OMARCHY_BUILD_JOBS="$jobs"', text)
        self.assertIn('Runner parallelism: nproc=$(nproc) OMARCHY_BUILD_JOBS=$jobs', text)
        for env_flag in (
            '-e CCACHE_DIR=/src/cache/ccache',
            '-e CCACHE_MAXSIZE="$ccache_size"',
            '-e CCACHE_COMPRESSION=true',
            '-e CCACHE_COMPRESSIONLEVEL=6',
            '-e CCACHE_COMPILERCHECK=content',
            '-e CCACHE_NOHASHDIR=true',
            '-e "CCACHE_SLOPPINESS=time_macros,file_macro,locale,pch_defines,include_file_ctime,include_file_mtime,random_seed"',
        ):
            self.assertIn(env_flag, text)

    def test_docker_gets_ccache_arguments_for_exactly_the_cached_packages(self):
        text = WORKFLOW.read_text()
        cached = json.loads(re.search(r"fromJSON\('(\[[^']+\])'\), matrix\.package", text).group(1))
        script = text.split('          ccache_args=()\n', 1)[1].split('          docker run ', 1)[0]
        script = 'ccache_args=()\n' + script.replace("'${{ matrix.package }}'", '"$1"') + 'printf "%s\\n" "${ccache_args[@]}"\n'
        for package in (*cached, 'libinput'):
            with self.subTest(package=package), tempfile.TemporaryDirectory() as tmpdir:
                args = subprocess.run(['bash', '-euo', 'pipefail', '-c', script, 'test', package], cwd=tmpdir,
                                      capture_output=True, text=True, check=True).stdout.split('\n')
                self.assertEqual('CCACHE_DIR=/src/cache/ccache' in args, package in cached)
                links = any(arg.startswith('PATH=/usr/lib/ccache/bin:') for arg in args)
                self.assertEqual(links, package in cached and package != 'mesa-aurora')

    def test_packages_workflow_yaml_and_shell_syntax(self):
        subprocess.run(['bash', '-n', str(CI_BUILD)], check=True)
        if yaml is None:
            self.skipTest('PyYAML not installed')
        data = yaml.safe_load(WORKFLOW.read_text())
        steps = next(j['steps'] for j in data['jobs'].values() if 'package' in j.get('strategy', {}).get('matrix', {}))
        step_names = [s.get('name') for s in steps]
        self.assertIn('Verify the shared kernel build', step_names)
        self.assertIn('Restore compiler cache', step_names)
        self.assertIn('Save compiler cache', step_names)


if __name__ == '__main__':
    unittest.main()
