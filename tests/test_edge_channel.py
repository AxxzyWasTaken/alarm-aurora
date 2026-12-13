"""The ALARM Edge overlay feed and Edge images (aurora-distributions docs/edge-train.md)."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import edgelib  # noqa: E402
import updatelib  # noqa: E402


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


site = module('edge_channel_site', 'scripts/channel-site.py')
proof = module('edge_image_proof', 'scripts/edge-image-proof.py')


class OverlayProvenanceTests(unittest.TestCase):
    def test_one_attestation_covers_the_entire_downloaded_snapshot(self):
        files = {'manifest.json': b'manifest', 'edge-sources.json': b'sources', 'aurora-edge.db': b'database'}
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for name, data in files.items():
                (directory / name).write_bytes(data)
            hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
            (directory / 'SHA256SUMS').write_text(''.join(f'{digest}  {name}\n' for name, digest in hashes.items()))
            subjects = [{'name': name, 'digest': {'sha256': digest}} for name, digest in hashes.items()]
            complete = {'verificationResult': {'statement': {'subject': subjects}}}
            with patch.object(site.subprocess, 'run') as command:
                command.return_value.stdout = json.dumps([complete])
                self.assertEqual(site.verify_attestations(directory, 'aurora-silicon/alarm-aurora', 'edge'),
                                 'verified')
                command.return_value.stdout = json.dumps([
                    {'verificationResult': {'statement': {'subject': subjects[:2]}}},
                    {'verificationResult': {'statement': {'subject': subjects[::2]}}},
                ])
                with self.assertRaisesRegex(ValueError, 'does not cover every asset'):
                    site.verify_attestations(directory, 'aurora-silicon/alarm-aurora', 'edge')

    def test_frozen_base_uses_one_attested_release_and_exact_signer(self):
        repo = 'aurora-silicon/alarm-aurora'
        tag = 'testing-20261124.5'
        revision, fingerprint = '1' * 40, '2' * 40
        package = 'aura-1-aarch64.pkg.tar.zst'
        package_hash = hashlib.sha256(b'package').hexdigest()
        manifest = {'channel': 'testing', 'dry_run': False, 'architecture': 'aarch64',
                    'signing_key': fingerprint, 'packages': [{'filename': package, 'sha256': package_hash}]}
        for failure in (None, 'different database', 'missing package', 'duplicate package owner'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary) / 'base'
                artifacts = [] if failure == 'missing package' else [{'name': 'alarm-aura', 'packages': [package]}]
                if failure == 'duplicate package owner':
                    artifacts.append({'name': 'alarm-other', 'packages': [package]})
                inputs = {'publishing_commit': revision, 'artifacts': artifacts}
                files = {'manifest.json': json.dumps(manifest).encode(), 'publication-inputs.json': json.dumps(inputs).encode(),
                         'aurora.db.tar.gz': b'database', 'aurora.db.tar.gz.sig': b'signature'}
                hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
                hashes[package] = package_hash
                subjects = [{'name': name, 'digest': {'sha256': digest}} for name, digest in hashes.items()]
                files['SHA256SUMS'] = ''.join(f'{digest}  {name}\n' for name, digest in hashes.items()).encode()
                if failure == 'different database':
                    files['aurora.db.tar.gz'] = b'different database'

                def download(*_):
                    for name, data in files.items():
                        (directory / name).write_bytes(data)

                with patch.object(site.lib, 'gh', side_effect=download), patch.object(site.subprocess, 'run') as command:
                    command.return_value.stdout = json.dumps([{'verificationResult': {'statement': {'subject': subjects}}}])
                    if failure:
                        with self.assertRaises(ValueError):
                            site.fetch_edge_base(repo, tag, directory, Path(temporary), fingerprint)
                        continue
                    result = site.fetch_edge_base(repo, tag, directory, Path(temporary), fingerprint)
                    self.assertEqual(result, {'tag': tag, 'packaging_commit': revision,
                                              'manifest_sha256': hashes['manifest.json'],
                                              'database_sha256': hashes['aurora.db.tar.gz'],
                                              'provenance_sha256': hashes['publication-inputs.json']})
                    attestation, verification = [call.args[0] for call in command.call_args_list]
                    self.assertIn('refs/heads/main', attestation)
                    self.assertIn(revision, attestation)
                    self.assertEqual(verification[-2:], [str(directory / 'aurora.db.tar.gz.sig'),
                                                         str(directory / 'aurora.db.tar.gz')])

    def test_edge_image_requires_recorded_base_tag_and_verified_digests(self):
        repo = 'aurora-silicon/alarm-aurora'
        edge_tag = 'edge-20261124.1'
        base_tag = 'testing-20261124.5'
        other_tag = 'testing-20261125.1'
        revision, fingerprint = '1' * 40, '2' * 40
        package = 'aura-1-aarch64.pkg.tar.zst'
        package_hash = hashlib.sha256(b'package').hexdigest()
        base_manifest = {'channel': 'testing', 'dry_run': False, 'architecture': 'aarch64',
                         'signing_key': fingerprint, 'packages': [{'filename': package, 'sha256': package_hash}]}
        base_inputs = {'publishing_commit': revision, 'artifacts': [{'name': 'alarm-aura', 'packages': [package]}]}
        base_files = {'manifest.json': json.dumps(base_manifest).encode(),
                      'publication-inputs.json': json.dumps(base_inputs).encode(),
                      'aurora.db.tar.gz': b'base-database', 'aurora.db.tar.gz.sig': b'base-signature'}
        base_hashes = {name: hashlib.sha256(data).hexdigest() for name, data in base_files.items()}
        base_hashes['aurora.db'] = base_hashes['aurora.db.tar.gz']
        base_hashes[package] = package_hash
        recorded_base = {'tag': base_tag, 'packaging_commit': revision,
                         'manifest_sha256': base_hashes['manifest.json'],
                         'database_sha256': base_hashes['aurora.db.tar.gz'],
                         'provenance_sha256': base_hashes['publication-inputs.json']}
        overlay_manifest = {'channel': 'edge', 'dry_run': False, 'architecture': 'aarch64',
                            'signing_key': fingerprint, 'packages': []}

        for case in ('matching', 'different testing tag', 'drifted base digest', 'aurora.db mismatch',
                     'malformed base', 'legacy without base'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                out, work = root / 'edge-snapshot', root / 'work'
                release_tag = other_tag if case in ('different testing tag', 'legacy without base') else base_tag

                sources = {'schema': 1, 'channel': 'edge', 'packaged_sources': {'linux': LINUX, 'mesa': MESA}}
                if case == 'malformed base':
                    sources['base'] = None
                elif case != 'legacy without base':
                    sources['base'] = dict(recorded_base)

                overlay_files = {'manifest.json': json.dumps(overlay_manifest).encode(),
                                 'edge-sources.json': json.dumps(sources).encode(),
                                 'aurora-edge.db': b'edge-database', 'aurora-edge.db.sig': b'edge-signature'}
                overlay_hashes = {name: hashlib.sha256(data).hexdigest() for name, data in overlay_files.items()}
                overlay_subjects = [{'name': name, 'digest': {'sha256': digest}} for name, digest in overlay_hashes.items()]
                overlay_files['SHA256SUMS'] = ''.join(f'{digest}  {name}\n' for name, digest in overlay_hashes.items()).encode()

                served_base_files = dict(base_files)
                served_base_hashes = dict(base_hashes)
                if case == 'drifted base digest':
                    served_base_files['aurora.db.tar.gz'] = b'different-base-database'
                    served_base_hashes['aurora.db.tar.gz'] = hashlib.sha256(b'different-base-database').hexdigest()
                    served_base_hashes['aurora.db'] = served_base_hashes['aurora.db.tar.gz']
                elif case == 'aurora.db mismatch':
                    served_base_hashes['aurora.db'] = hashlib.sha256(b'other-aurora-db').hexdigest()
                base_subjects = [{'name': name, 'digest': {'sha256': digest}} for name, digest in served_base_hashes.items()]
                served_base_files['SHA256SUMS'] = ''.join(
                    f'{digest}  {name}\n' for name, digest in served_base_hashes.items()).encode()

                downloaded_tags = []

                def download(*args):
                    tag = args[2]
                    downloaded_tags.append(tag)
                    directory = Path(args[args.index('--dir') + 1])
                    bundle = overlay_files if tag == edge_tag else served_base_files
                    for name, data in bundle.items():
                        (directory / name).write_bytes(data)

                def run_cmd(cmd, **kwargs):
                    if cmd[:3] == ['gh', 'attestation', 'verify']:
                        subjects = overlay_subjects if str(out) in cmd[3] else base_subjects
                        return SimpleNamespace(stdout=json.dumps([{'verificationResult': {'statement': {'subject': subjects}}}]))
                    return SimpleNamespace(stdout='')

                with patch.object(site.lib, 'gh', side_effect=download), \
                     patch.object(site.subprocess, 'run', side_effect=run_cmd) as command:
                    if case == 'different testing tag':
                        with self.assertRaisesRegex(ValueError, f'requires base {base_tag}'):
                            site.authenticate_edge_image(repo, edge_tag, release_tag, out, work, root, fingerprint)
                        self.assertEqual(downloaded_tags, [edge_tag])
                    elif case == 'drifted base digest':
                        with self.assertRaisesRegex(ValueError, 'differs from the overlay source record'):
                            site.authenticate_edge_image(repo, edge_tag, release_tag, out, work, root, fingerprint)
                    elif case == 'aurora.db mismatch':
                        with self.assertRaisesRegex(ValueError, 'aurora.db differs'):
                            site.authenticate_edge_image(repo, edge_tag, release_tag, out, work, root, fingerprint)
                    elif case == 'malformed base':
                        with self.assertRaisesRegex(ValueError, 'invalid Edge base record'):
                            site.authenticate_edge_image(repo, edge_tag, release_tag, out, work, root, fingerprint)
                    elif case == 'legacy without base':
                        result = site.authenticate_edge_image(repo, edge_tag, release_tag, out, work, root, fingerprint)
                        self.assertEqual(result, {'edge_tag': edge_tag, 'release_tag': other_tag, 'base': None})
                        self.assertEqual(downloaded_tags, [edge_tag])
                    else:
                        result = site.authenticate_edge_image(repo, edge_tag, release_tag, out, work, root, fingerprint)
                        self.assertEqual(result, {'edge_tag': edge_tag, 'release_tag': base_tag, 'base': recorded_base})
                        self.assertEqual(downloaded_tags, [edge_tag, base_tag])
                        calls = [call.args[0] for call in command.call_args_list]
                        self.assertIn('refs/heads/main', calls[0])
                        self.assertEqual(calls[1][-2:], [str(out / 'aurora-edge.db.sig'), str(out / 'aurora-edge.db')])
                        self.assertIn(revision, calls[2])
                        self.assertEqual(calls[3][-2:], [str(work / 'edge-base/aurora.db.tar.gz.sig'),
                                                         str(work / 'edge-base/aurora.db.tar.gz')])

LINUX = {'repository': 'aurora-silicon/linux', 'branch': 'aurora-edge', 'revision': '1' * 40, 'tree': '2' * 40}
MESA = {'repository': 'aurora-silicon/mesa', 'branch': 'aurora-edge', 'revision': '3' * 40, 'tree': '4' * 40}
PACMAN = """[options]
Architecture = aarch64

[core]
Include = /etc/pacman.d/mirrorlist
"""


class OverlayTests(unittest.TestCase):
    def test_edge_tags_are_their_own_namespace(self):
        self.assertEqual(edgelib.snapshot('edge-20261121.1'), 'edge-20261121.1')
        for tag in ('testing-20261121.1', 'edge-latest', 'edge-20261121.1/x'):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                edgelib.snapshot(tag)
        self.assertEqual(edgelib.testing_snapshot('testing-20261124.5'), 'testing-20261124.5')
        for tag in ('testing', 'testing-20261124.0', 'edge-20261124.5', 'testing-20261124.5/x'):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                edgelib.testing_snapshot(tag)

    def test_the_overlay_carries_only_kernel_and_mesa_packages(self):
        rows = [('linux-aurora', 'linux-aurora', '7.3.0.aurora1-43'),
                ('linux-aurora', 'linux-aurora-headers', '7.3.0.aurora1-43'),
                ('mesa-aurora', 'vulkan-aurora', '26.3.0-35'), ('mesa-aurora', 'mesa-aurora', '26.3.0-35'),
                ('aurora-flatpak-gl', 'aurora-flatpak-gl', '26.3.0-35'),
                ('mesa-aurora-fex-guest', 'mesa-aurora-fex-guest', '26.3.0-35')]
        self.assertEqual(edgelib.select(rows), sorted(name for _, name, _ in rows))
        with self.assertRaisesRegex(ValueError, 'not a kernel or Mesa'):
            edgelib.select(rows + [('aura', 'aura', '1.0.0b14-1')])
        with self.assertRaisesRegex(ValueError, 'one version'):
            edgelib.select(rows + [('mesa-aurora', 'opencl-rusticl-aurora', '26.3.0-34')])
        with self.assertRaisesRegex(ValueError, 'one version'):
            edgelib.select(rows[2:])

    def test_staging_may_change_only_the_pair_recipes(self):
        edgelib.check_staging_files(['sources.json', 'packages/linux-aurora/PKGBUILD', 'packages/linux-aurora/config',
                                     'packages/mesa-aurora/PKGBUILD', 'packages/aurora-flatpak-gl/PKGBUILD'])
        for path in ('packages/aura/PKGBUILD', '.github/workflows/packages.yml', 'scripts/build-package'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'outside the kernel and Mesa'):
                edgelib.check_staging_files(['sources.json', path])

    def test_packaged_sources_are_one_pair(self):
        sources = {'kernel-aurora': {'commit': LINUX['revision']}, 'mesa-aurora': {'commit': MESA['revision']},
                   'mesa-aurora-fex-guest': {'commit': MESA['revision']}}
        trees = {'linux': LINUX['tree'], 'mesa': MESA['tree']}
        self.assertEqual(edgelib.packaged_sources(sources, trees),
                         {'linux': dict(LINUX, branch='main'), 'mesa': dict(MESA, branch='aurora-wip')})
        sources['mesa-aurora-fex-guest']['commit'] = '5' * 40
        with self.assertRaisesRegex(ValueError, 'one Mesa'):
            edgelib.packaged_sources(sources, trees)

    def test_packaged_kernel_pin_matches_the_source_lockfile(self):
        sources = json.loads((ROOT / 'sources.json').read_text())
        trees = {'linux': LINUX['tree'], 'mesa': MESA['tree']}
        pair = edgelib.packaged_sources(sources, trees)
        self.assertEqual(pair['linux']['revision'], sources['kernel-aurora']['commit'])
        self.assertEqual(pair['mesa']['revision'], sources['mesa-aurora']['commit'])

    def test_image_base_requires_exact_match_when_recorded_and_keeps_legacy_overlays(self):
        base = {'tag': 'testing-20261124.5', 'packaging_commit': '1' * 40,
                'manifest_sha256': 'a' * 64, 'database_sha256': 'b' * 64, 'provenance_sha256': 'c' * 64}
        record = {'schema': 1, 'channel': 'edge', 'base': base}
        self.assertEqual(edgelib.image_base(record, 'testing-20261124.5'), base)
        with self.assertRaisesRegex(ValueError, 'requires base testing-20261124.5'):
            edgelib.image_base(record, 'testing-20261125.1')
        legacy = {'schema': 1, 'channel': 'edge'}
        self.assertIsNone(edgelib.image_base(legacy, 'testing-20261125.1'))
        for bad in ({'schema': 1, 'channel': 'edge', 'base': None},
                    {'schema': 1, 'channel': 'edge', 'base': dict(base, tag='edge-20261124.1')},
                    {'schema': 1, 'channel': 'edge', 'base': dict(base, database_sha256='short')},
                    {'schema': 2, 'channel': 'edge'}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                edgelib.image_base(bad, 'testing-20261124.5')


class GateTests(unittest.TestCase):
    def record(self, tag='edge-20261121.1'):
        return {'schema_version': 1, 'release': 'alpha.4', 'pair': {'linux': LINUX, 'mesa': MESA},
                'distributions': {'arch': {'repository': 'aurora-silicon/alarm-aurora', 'snapshot': tag}}}

    def sources(self, mesa=None):
        return {'schema': 1, 'channel': 'edge', 'packaged_sources': {'linux': LINUX, 'mesa': mesa or MESA}}

    def test_edge_is_a_channel_with_its_own_database(self):
        self.assertIn('edge', site.CHANNELS)
        self.assertEqual(site.database('edge'), 'aurora-edge')
        self.assertEqual(site.database('testing'), 'aurora')
        self.assertTrue(site.publisher('edge').endswith('/publish-edge.yml'))
        updatelib.record_channel(updatelib.empty_channels('aurora-silicon/alarm-aurora'), 'edge', {'tag': 'edge-20261121.1'})

    def test_only_the_adopted_train_snapshot_moves_the_overlay(self):
        edgelib.edge_gate(self.record(), 'edge-20261121.1', self.sources())
        for record, tag, sources, message in (
                (self.record('edge-20261120.1'), 'edge-20261121.1', self.sources(), 'adopted Edge train'),
                (self.record(), 'edge-20261121.1', self.sources(mesa=dict(MESA, revision='5' * 40)), 'pair'),
                (None, 'edge-20261121.1', self.sources(), 'adopted Edge train')):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                edgelib.edge_gate(record, tag, sources)

    def test_four_distribution_train_requires_its_exact_snapshot_and_pair(self):
        record = dict(self.record(), schema_version=3)
        edgelib.edge_gate(record, 'edge-20261121.1', self.sources())
        with self.assertRaisesRegex(ValueError, 'adopted Edge train'):
            edgelib.edge_gate(record, 'edge-20261121.2', self.sources())
        with self.assertRaisesRegex(ValueError, 'pair'):
            edgelib.edge_gate(record, 'edge-20261121.1', self.sources(mesa=dict(MESA, revision='5' * 40)))

    def test_assembly_gates_the_source_record_from_the_authenticated_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            train = root / 'train.json'
            train.write_text(json.dumps(self.record()))
            args = SimpleNamespace(repository='aurora-silicon/alarm-aurora', channel='edge',
                                   tag='edge-20261121.1', edge_train=train, work=root / 'work',
                                   site=root / 'site', site_url='unused')

            def fetch(repository, tag, destination, home, fingerprint, channel):
                destination.mkdir(parents=True)
                (destination / 'edge-sources.json').write_text(json.dumps(self.sources()))
                return 'verified'

            with (patch.object(site.lib, 'load_channels', return_value={'channels': {}}),
                  patch.object(site.lib, 'gh', side_effect=AssertionError('separate source download')),
                  patch.object(site, 'keyring', return_value=(root / 'keys', 'key')),
                  patch.object(site, 'fetch_snapshot', side_effect=fetch) as snapshot_fetch,
                  patch.object(site, 'live_database', side_effect=RuntimeError('gate passed'))):
                with self.assertRaisesRegex(RuntimeError, 'gate passed'):
                    site.assemble(args)
            snapshot_fetch.assert_called_once()


class ImageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        modules = self.root / 'usr/lib/modules/7.3.0-aurora1-43-aurora'
        modules.mkdir(parents=True)
        (modules / 'vmlinuz').write_bytes(b'kernel image')
        (self.root / 'usr/lib/libvulkan_asahi.so').write_bytes(b'mesa dso')
        (self.root / 'etc').mkdir()
        self.sources = {'linux': LINUX, 'mesa': MESA}

    def write_conf(self, text):
        (self.root / 'etc/pacman.conf').write_text(text)

    def test_build_and_sealed_sections(self):
        text = edgelib.add_sections(PACMAN, 'testing-20261121.1', 'edge-20261121.1')
        self.assertLess(text.index('[aurora-edge]'), text.index('[aurora]'))
        self.assertLess(text.index('[aurora]'), text.index('[core]'))
        self.assertIn('Server = https://github.com/aurora-silicon/alarm-aurora/releases/download/edge-20261121.1\n', text)
        sealed = edgelib.seal(text, 'testing-20261121.1', 'edge-20261121.1')
        self.assertIn('[aurora-edge]\nSigLevel = Required DatabaseRequired\nServer = ' + edgelib.FEED + '\n', sealed)
        self.assertIn('[aurora]\nSigLevel = Required DatabaseRequired\n'
                      'Server = https://aurorasilicon.org/alarm-aurora/testing/aarch64\n', sealed)
        self.assertNotIn('alarm-aurora/releases/download', sealed)
        plain = edgelib.add_sections(PACMAN, 'testing-20261121.1', None)
        self.assertNotIn('[aurora-edge]', plain)

    def test_proof_records_the_overlay_build(self):
        self.write_conf(edgelib.seal(edgelib.add_sections(PACMAN, 'testing-20261121.1', 'edge-20261121.1'),
                                     'testing-20261121.1', 'edge-20261121.1'))
        result = proof.proof(self.root, 'arch-kde', 'edge-20261121.1', self.sources)
        self.assertEqual((result['schema'], result['distribution'], result['channel']), (2, 'arch', 'edge'))
        self.assertEqual(result['feed'], edgelib.FEED)
        self.assertEqual(result['files']['kernelImageSHA256'], 'sha256:' + hashlib.sha256(b'kernel image').hexdigest())
        self.assertEqual(result['files']['mesaDsoSHA256'], 'sha256:' + hashlib.sha256(b'mesa dso').hexdigest())

    def test_proof_hashes_the_renamed_vulkan_driver(self):
        # Mesa renames libvulkan_asahi.so to libvulkan_aurora.so; the new name wins.
        self.write_conf(edgelib.seal(edgelib.add_sections(PACMAN, 'testing-20261121.1', 'edge-20261121.1'),
                                     'testing-20261121.1', 'edge-20261121.1'))
        (self.root / 'usr/lib/libvulkan_aurora.so').write_bytes(b'aurora dso')
        for present in ('both', 'new only'):
            with self.subTest(present=present):
                result = proof.proof(self.root, 'arch-kde', 'edge-20261121.1', self.sources)
                self.assertEqual(result['files']['mesaDsoSHA256'],
                                 'sha256:' + hashlib.sha256(b'aurora dso').hexdigest())
                (self.root / 'usr/lib/libvulkan_asahi.so').unlink(missing_ok=True)

    def test_an_image_without_the_overlay_first_has_no_proof(self):
        self.write_conf(edgelib.seal(edgelib.add_sections(PACMAN, 'testing-20261121.1', None), 'testing-20261121.1', None))
        with self.assertRaisesRegex(ValueError, 'Edge feed'):
            proof.proof(self.root, 'arch-kde', 'edge-20261121.1', self.sources)


class WorkflowTests(unittest.TestCase):
    def test_overlay_is_signed_only_on_main_in_the_signing_environment(self):
        text = (ROOT / '.github/workflows/publish-edge.yml').read_text()
        collect, rest = text.split('\n  sign:\n', 1)
        sign = rest.split('\n  release:\n', 1)[0]
        self.assertIn('environment: testing-signing', sign)
        self.assertIn('--network none', sign)
        self.assertIn('--repository-name aurora-edge', sign)
        self.assertNotIn('secrets.', collect)
        self.assertIn("github.ref == 'refs/heads/main'", collect)

    def test_deploys_and_images_know_edge(self):
        deploy = (ROOT / '.github/workflows/deploy-snapshot.yml').read_text()
        self.assertIn('options: [testing, stable, edge]', deploy)
        self.assertIn('site/installer/edge-train.json', deploy)
        images = (ROOT / '.github/workflows/images.yml').read_text()
        self.assertIn('options: [testing, stable, edge]', images)
        self.assertIn('out/*-installer/edge-image-proof.json', images)
        self.assertIn('scripts/channel-site.py edge-image', images)
        self.assertIn('--release-tag "$RELEASE_TAG"', images)
        self.assertLess(images.index('scripts/channel-site.py edge-image'), images.index('scripts/build-image'))
        build = (ROOT / 'scripts/build-image').read_text()
        self.assertIn('edgelib.image_base(', build)
        self.assertIn("base['database_sha256']", build)


if __name__ == '__main__':
    unittest.main()


closure = module('edge_closure', 'scripts/check-edge-closure.py')
feed = module('feed_depends_for_edge', 'scripts/check-feed-depends.py')


def package(name, version, depends=(), conflicts=(), provides=()):
    return {'name': name, 'version': version, 'depends': list(depends), 'conflicts': list(conflicts),
            'provides': list(provides)}


class ClosureTests(unittest.TestCase):
    """[aurora-edge] must resolve against the served [aurora] Testing feed and Arch Linux ARM."""

    def setUp(self):
        self.overlay = [package('linux-aurora', '7.3.0.aurora1-43', depends=('avd-fw>=0.1.aurora3', 'kmod')),
                        package('mesa-aurora', '1:26.3.0-35', depends=('libdrm',), provides=('mesa=26.3.0',))]
        self.testing = [package('linux-aurora', '7.3.0.aurora1-41'), package('avd-fw', '0.1.aurora3-1'),
                        package('aurora-boot', '20261018-20', depends=('linux-aurora>=7.3.0.aurora1-37',)),
                        package('mesa-aurora', '1:26.3.0-30')]
        self.upstream = [feed.Package('kmod', '34-1', origin='core'), feed.Package('libdrm', '2.4.124-1', origin='extra'),
                         feed.Package('avd-fw', '0.1-1', origin='extra')]
        self.aurora = {'linux-aurora', 'avd-fw', 'aurora-boot', 'mesa-aurora', 'aura'}

    def problems(self):
        return closure.problems(self.overlay, self.testing, self.upstream, self.aurora)

    def test_a_consistent_overlay_passes(self):
        self.assertEqual(self.problems(), [])

    def test_an_overlay_depend_testing_does_not_meet_is_refused(self):
        self.overlay[0]['depends'] = ['avd-fw>=0.1.aurora4', 'kmod']
        found = self.problems()
        self.assertTrue(found and 'avd-fw>=0.1.aurora4' in found[0], found)

    def test_an_aurora_package_testing_dropped_is_refused(self):
        # avd-fw is an Aurora recipe: it must come from Aurora's feeds, not from upstream.
        self.overlay[0]['depends'] = ['avd-fw>=0.1.aurora4', 'kmod']
        self.testing = [row for row in self.testing if row['name'] != 'avd-fw']
        found = self.problems()
        self.assertTrue(found and 'avd-fw' in found[0] and 'Testing' in found[0], found)

    def test_an_upstream_depend_no_repository_serves_is_refused(self):
        self.upstream = [row for row in self.upstream if row.name != 'libdrm']
        found = self.problems()
        self.assertTrue(found and 'libdrm' in found[0] and 'Arch Linux ARM' in found[0], found)

    def test_a_testing_floor_above_the_edge_kernel_is_refused(self):
        self.testing[2]['depends'] = ['linux-aurora>=7.3.0.aurora1-44']
        found = self.problems()
        self.assertTrue(found and 'aurora-boot' in found[0] and 'Testing copy' in found[0], found)

    def test_a_testing_conflict_with_the_edge_kernel_is_refused(self):
        self.testing.append(package('aurora-sep', '0.3-1', conflicts=('linux-aurora<7.3.0.aurora1-44',)))
        found = self.problems()
        self.assertTrue(found and 'aurora-sep' in found[0], found)

    def test_an_overlay_provide_satisfies_testing(self):
        self.testing.append(package('mesa-demos', '9.0-1', depends=('mesa>=26.3',)))
        self.assertEqual(self.problems(), [])
        self.testing[-1]['depends'] = ['mesa>=27']
        self.assertTrue(self.problems())

    def test_aurora_names_come_from_every_recipe_in_the_repository(self):
        names = closure.aurora_names(ROOT)
        for name in ('avd-fw', 'linux-aurora', 'aurora-userpages', 'vulkan-aurora', 'alsa-card-profiles',
                     'aurora-stage2-trial', 'linux-asahi'):
            self.assertIn(name, names)
        self.assertNotIn('kmod', names)

    def test_a_missing_or_unreadable_database_fails_the_deploy(self):
        with tempfile.TemporaryDirectory() as temporary:
            served = Path(temporary) / 'site'
            (served / 'edge/aarch64').mkdir(parents=True)
            (served / 'testing/aarch64').mkdir(parents=True)
            (served / 'testing/aarch64/aurora.db.tar.gz').write_bytes(b'not a pacman database')
            with self.assertRaisesRegex(SystemExit, 'close over'):
                site.check_closure(served)
            (served / 'edge/aarch64/aurora-edge.db.tar.gz').write_bytes(b'not a pacman database either')
            with self.assertRaisesRegex(SystemExit, 'close over'):
                site.check_closure(served)

    def test_the_deploy_runs_the_check_whenever_both_feeds_are_served(self):
        text = (ROOT / 'scripts/channel-site.py').read_text()
        self.assertIn("if target.get('edge') and target.get('testing'):\n        check_closure(site)", text)


class SplitPackageTests(unittest.TestCase):
    def test_pkgname_is_read_without_running_the_recipe(self):
        self.assertEqual(edgelib.pkgnames((ROOT / 'packages/linux-aurora/PKGBUILD').read_text()),
                         ['linux-aurora', 'linux-aurora-headers', 'aurora-userpages'])
        self.assertEqual(edgelib.pkgnames((ROOT / 'packages/mesa-aurora/PKGBUILD').read_text()),
                         ['mesa-aurora', 'vulkan-aurora', 'opencl-rusticl-aurora', 'vulkan-lavapipe-aurora'])
        self.assertEqual(edgelib.pkgnames('pkgname=aurora-flatpak-gl\n'), ['aurora-flatpak-gl'])
        with self.assertRaisesRegex(ValueError, 'pkgname'):
            edgelib.pkgnames('pkgname=("$other")\n')

    def test_every_recipe_in_the_repository_is_readable(self):
        for recipe in sorted((ROOT / 'packages').glob('*/PKGBUILD')):
            with self.subTest(recipe=recipe.parent.name):
                self.assertTrue(edgelib.pkgnames(recipe.read_text()))
        self.assertIn('alsa-card-profiles', edgelib.pkgnames((ROOT / 'packages/pipewire/PKGBUILD').read_text()))

    def test_literal_provides_are_read_and_computed_ones_left_to_the_databases(self):
        text = '''pkgbase=linux-aurora
provides=(WIREGUARD-MODULE linux-asahi=${pkgver} "${_ctxr_provides[@]}")
  provides=("vulkan-asahi=$epoch:$pkgver" 'vulkan-driver'
            libvulkan_lvp.so  # trailing comment
            lib$_pwname.so)
'''
        self.assertEqual(edgelib.provided_names(text),
                         ['WIREGUARD-MODULE', 'linux-asahi', 'vulkan-asahi', 'vulkan-driver', 'libvulkan_lvp.so'])

    def test_every_split_package_must_be_in_the_overlay(self):
        expected = ['linux-aurora', 'linux-aurora-headers', 'aurora-userpages']
        edgelib.check_complete(['aurora-userpages', 'linux-aurora', 'linux-aurora-headers'], expected)
        with self.assertRaisesRegex(ValueError, 'linux-aurora-headers'):
            edgelib.check_complete(['linux-aurora', 'aurora-userpages'], expected)
        with self.assertRaisesRegex(ValueError, 'extra'):
            edgelib.check_complete(expected + ['linux-aurora-docs'], expected)


class EdgeDocsTests(unittest.TestCase):
    def test_docs_state_what_alarm_edge_qualifies_and_how_to_roll_back(self):
        text = (ROOT / 'docs/updates.md').read_text()
        self.assertIn('qualifies only the kernel and Mesa', text)
        self.assertIn('epoch', text)
