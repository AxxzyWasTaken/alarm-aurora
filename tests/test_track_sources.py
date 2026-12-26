import datetime
import hashlib
import importlib.util
import json
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import sys as _sys
_sys.dont_write_bytecode = True  # scripts/ is scanned with bash -n in CI

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('track_sources', ROOT / 'scripts/track-sources.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
NEW = 'c' * 40
TODAY = datetime.date(2099, 10, 23)


class PairedSourceTests(unittest.TestCase):
    def test_aura_update_preserves_identical_stage1_source(self):
        source = {'commit': 'a' * 40, 'sha256': 'b' * 64}
        nested = {'extra_sources': {'aura-stage1': source}}
        for pair in ({**source, **nested}, {**nested, **source}):
            text = json.dumps({'aura': pair}, indent=2) + '\n'
            pins = json.loads(text)
            pins['aura'].update(commit='c' * 40, sha256='d' * 64)
            updated = module.tl.edit_pins_text(text, pins)
            self.assertEqual(updated, json.dumps(pins, indent=2) + '\n')
            self.assertEqual(json.loads(updated)['aura']['extra_sources']['aura-stage1'], source)


def kernel_payload(release):
    return {'payload_release': release, 'payload_url': f'https://example.org/kernel-dist-{release}.tar.xz',
            'payload_sha256': 'e' * 64}


class AlarmRecipeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in list(module.RECIPES.values()) + ['mesa-aurora-fex-guest', 'aurora-flatpak-gl', 'aurora-flatpak-gl-x86_64']:
            shutil.copytree(ROOT / 'packages' / name, self.root / 'packages' / name)
        self.pins = json.loads((ROOT / 'sources.json').read_text())
        (self.root / 'sources.json').write_text(json.dumps(self.pins))

    def item(self, key, **extra):
        # Far-future dates keep these tests independent of the pins the
        # tracker may already have moved in this checkout.
        item = {'key': key, 'old': self.pins[key]['commit'], 'new': NEW,
                'new_date': '2099-10-23T02:20:18Z', **extra}
        if key in ('mesa-aurora', 'kernel-aurora', 'fex-emu', 'aurora-steam-native', 'aurora-stub-tools') or key in module.SINGLE_ARCHIVE_RECIPES:
            pins = json.loads((self.root / 'sources.json').read_text())
            pins[key].update(commit=item['new'], sha256='d' * 64, **extra.get('payload', {}))
            (self.root / 'sources.json').write_text(json.dumps(pins))
        return item

    def field(self, name, field):
        for line in (self.root / 'packages' / name / 'PKGBUILD').read_text().splitlines():
            if line.startswith(field + '='):
                return line.split('=', 1)[1]
        raise AssertionError(field)

    def mesa_release(self):
        """The recipe's own Mesa release (27.0.0-devel), so these tests keep
        passing when upstream moves to a new major version."""
        upstream = self.field('mesa-aurora', 'pkgver').rsplit('.', 2)[0].replace('_', '-')
        return {'upstream_version': upstream, 'version': upstream.split('-', 1)[0]}

    def test_aura_moves_commit_qualification_record_and_its_checksum(self):
        item = self.item('aura')
        stage1 = self.pins['aura']['extra_sources']['aura-stage1']['commit']
        release = re.sub(r'\.r\d{8}$', '', self.field('aura', 'pkgver'))
        module.update_recipe(self.root, item, TODAY)
        directory = self.root / 'packages/aura'
        self.assertEqual(self.field('aura', '_commit'), NEW)
        self.assertEqual(self.field('aura', '_stage1_commit'), stage1)
        self.assertEqual(self.field('aura', 'pkgver'), release + '.r20991023')
        self.assertEqual(self.field('aura', 'pkgrel'), '1')
        record = json.loads((directory / 'build-qualification.json').read_text())
        self.assertEqual(record['source_commit'], NEW)
        self.assertFalse(record['hardware_tested'])
        digest = hashlib.sha256((directory / 'build-qualification.json').read_bytes()).hexdigest()
        self.assertIn(digest, (directory / 'PKGBUILD').read_text())
        self.assertEqual(item['package_version'], release + '.r20991023-1')

    def test_comments_keep_the_commits_they_cite(self):
        pkgbuild = self.root / 'packages/aura/PKGBUILD'
        old = self.pins['aura']['commit']
        pkgbuild.write_text(f'# Earlier note about {old[:9]}\n' + pkgbuild.read_text())
        module.update_recipe(self.root, self.item('aura'), TODAY)
        self.assertTrue(pkgbuild.read_text().startswith(f'# Earlier note about {old[:9]}\n'))
        self.assertEqual(self.field('aura', '_commit'), NEW)

    def test_single_archives_keep_local_sources_and_update_the_checksum(self):
        tracking = module.tl.load_tracking(ROOT)['sources']
        for name in module.SINGLE_ARCHIVE_RECIPES:
            with self.subTest(name=name):
                directory = self.root / 'packages' / name
                local_before = module.local_sources(directory)
                pkgbuild = directory / 'PKGBUILD'
                checksums = re.search(r'^sha256sums=\([^)]*\)', pkgbuild.read_text(), re.M)[0]
                archive_digest = re.search(r"[0-9a-f]{64}", checksums)[0]
                previous = int(self.field(name, 'pkgrel'))
                item = self.item(name)
                checksum = 'd' * 64
                self.pins[name].update(commit=NEW, sha256=checksum)
                (self.root / 'sources.json').write_text(json.dumps(self.pins))
                module.update_recipe(self.root, item, TODAY)
                self.assertEqual(tracking[name]['merge'], 'manual')
                self.assertEqual(self.field(name, '_commit'), NEW)
                self.assertIn(checksums.replace(archive_digest, checksum, 1), pkgbuild.read_text())
                self.assertEqual(int(self.field(name, 'pkgrel')), previous + 1)
                self.assertEqual(module.local_sources(directory), local_before)

    def test_git_sources_preserve_checkout_layout_and_increment_pkgrel(self):
        tracking = module.tl.load_tracking(ROOT)['sources']
        for name in ('alsa-ucm-conf-aurora', 'aurora-bless', 'uboot-aurora'):
            with self.subTest(name=name):
                before = int(self.field(name, 'pkgrel'))
                source = self.field(name, 'source')
                sums = self.field(name, 'sha256sums')
                item = self.item(name)
                module.update_recipe(self.root, item, TODAY)
                self.assertEqual(tracking[name]['merge'], 'manual')
                self.assertEqual(self.field(name, '_commit'), NEW)
                self.assertEqual(self.field(name, 'source'), source)
                self.assertEqual(self.field(name, 'sha256sums'), sums)
                self.assertEqual(int(self.field(name, 'pkgrel')), before + 1)
                self.assertTrue(any(re.fullmatch(pattern, f'packages/{name}/PKGBUILD')
                                    for pattern in module.PATCH_PATHS))

    def test_git_source_must_use_the_commit_assignment(self):
        name = 'aurora-bless'
        pkgbuild = self.root / 'packages' / name / 'PKGBUILD'
        pkgbuild.write_text(pkgbuild.read_text().replace('#commit=$_commit', '#branch=main'))
        with self.assertRaisesRegex(ValueError, 'Git source pinned by _commit'):
            module.update_recipe(self.root, self.item(name), TODAY)

    def test_same_day_aura_update_increments_pkgrel(self):
        pkgbuild = self.root / 'packages/aura/PKGBUILD'
        text = pkgbuild.read_text()
        current = self.field('aura', 'pkgver')
        pkgbuild.write_text(text.replace(f'pkgver={current}', 'pkgver=0.1.0.r20991023'))
        before = int(self.field('aura', 'pkgrel'))
        module.update_recipe(self.root, self.item('aura'), TODAY)
        self.assertEqual(int(self.field('aura', 'pkgrel')), before + 1)

    def test_mesa_version_encodes_upstream_release_date_and_commit(self):
        release = self.mesa_release()
        item = self.item('mesa-aurora', **release)
        module.update_recipe(self.root, item, TODAY)
        pkgver = release['upstream_version'].replace('-', '_') + '.209910230220.' + NEW[:11]
        self.assertEqual(self.field('mesa-aurora', 'pkgver'), pkgver)
        self.assertEqual(self.field('mesa-aurora', 'pkgrel'), '1')
        self.assertEqual(self.field('mesa-aurora', '_commit'), NEW)
        self.assertTrue(item['package_version'].startswith('1:' + pkgver))
        for name in ('mesa-aurora-fex-guest', 'aurora-flatpak-gl', 'aurora-flatpak-gl-x86_64'):
            self.assertEqual(self.field(name, '_commit'), NEW)
            self.assertEqual(self.field(name, '_sha256'), 'd' * 64)
            self.assertEqual(self.field(name, 'pkgver'), self.field('mesa-aurora', 'pkgver'))
            self.assertEqual(self.field(name, 'pkgrel'), self.field('mesa-aurora', 'pkgrel'))
        pins = json.loads((self.root / 'sources.json').read_text())
        self.assertEqual(pins['mesa-aurora-fex-guest'], pins['mesa-aurora'])
        self.assertEqual(module.ci_inputs(['mesa-aurora']), {'packages.yml': {
            'packages': 'aurora-flatpak-gl aurora-flatpak-gl-x86_64 mesa-aurora mesa-aurora-fex-guest'}})

    def test_a_later_same_day_mesa_update_still_upgrades(self):
        first = self.item('mesa-aurora', **self.mesa_release(), new='f' * 40,
                          new_date='2099-10-23T01:00:00Z')
        module.update_recipe(self.root, first, TODAY)
        second = self.item('mesa-aurora', **self.mesa_release(), new='a' * 40,
                           new_date='2099-10-23T03:00:00Z')
        second['old'] = 'f' * 40
        module.update_recipe(self.root, second, TODAY)
        self.assertEqual(module.lib.alpm_vercmp(second['package_version'], first['package_version']), 1)

    def test_an_update_that_would_not_upgrade_is_refused(self):
        first = self.item('mesa-aurora', **self.mesa_release(),
                          new_date='2099-10-23T03:00:00Z')
        module.update_recipe(self.root, first, TODAY)
        older = self.item('mesa-aurora', **self.mesa_release(), new='d' * 40,
                          new_date='2099-10-23T01:00:00Z')
        older['old'] = NEW
        with self.assertRaisesRegex(ValueError, 'would not upgrade'):
            module.update_recipe(self.root, older, TODAY)

    def test_kernel_follows_the_shared_build(self):
        old = self.pins['kernel-aurora']['commit']
        for number, (release, version) in enumerate((('7.9.0-rc1-aurora1', '7.9.0rc1.aurora1-1'),
                                                     ('7.9.0-rc1-aurora2', '7.9.0rc1.aurora2-1'),
                                                     ('7.9.0-aurora1', '7.9.0.aurora1-1'))):
            with self.subTest(release=release):
                item = self.item('kernel-aurora', payload=kernel_payload(release))
                item.update(old=old, new=str(number) * 40)
                self.assertEqual(module.update_recipe(self.root, item, TODAY), [])
                self.assertEqual(item['package_version'], version)
                self.assertEqual(self.field('linux-aurora', '_sha256'), 'e' * 64)
                recipe = self.root / 'packages/linux-aurora/PKGBUILD'
                self.assertEqual(subprocess.check_output(['bash', '-c', 'source "$1"; echo "$_release"', '-', recipe],
                                                         text=True).strip(), release)
                old = item['new']

    def test_fex_source_needs_a_manual_proton_release(self):
        sources = module.tl.load_tracking(ROOT)['sources']
        pins = module.tl.load_pins(ROOT)
        steam = 'aurora-steam-native'
        tracking = {'sources': {key: sources[key] for key in ('fex-emu', steam)}}
        self.assertEqual(pins['fex-emu']['commit'], pins['aurora-proton']['fex_commit'])
        self.assertIn('corresponding_source', pins['aurora-proton'])
        for state in ('ahead', 'diverged'):
            with self.subTest(state=state):
                items = module.tl.plan(ROOT, tracking, pins,
                                       lambda *_: {'sha': NEW, 'date': '', 'subject': ''},
                                       lambda *_, **kw: {'status': state})
                host = next(item for item in items if item['key'] == 'fex-emu')
                self.assertEqual(host['status'], 'manual-update-required')
                self.assertEqual(host['new'], NEW)
                self.assertEqual(bool(host.get('rewritten')), state == 'diverged')
                self.assertEqual([x['key'] for x in items if x['status'] == 'update'], [steam])
                auto, reasons = module.tl.merge_decision([host], None)
                self.assertFalse(auto)
                summary = module.tl.summary_markdown('example/repo', [host], None, auto, reasons, [])
                self.assertIn('aurora-proton', summary)
                self.assertIn(NEW[:12], summary)

    def test_current_fex_pin_does_not_hold_other_updates(self):
        entry = module.tl.load_tracking(ROOT)['sources']['fex-emu']
        pins = module.tl.load_pins(ROOT)
        tip = {'sha': pins['fex-emu']['commit'], 'date': '', 'subject': ''}
        items = module.tl.plan(ROOT, {'sources': {'fex-emu': entry}}, pins, lambda *_: tip)
        self.assertEqual(items[0]['status'], 'current')
        self.assertEqual(module.tl.merge_decision(items, None), (True, []))

    def test_fex_and_steam_versions_carry_the_commit_time_and_commit(self):
        for key, base, epoch in (('fex-emu', '2610', ''), ('aurora-steam-native', '0', '1:')):
            with self.subTest(package=key):
                item = self.item(key)
                module.update_recipe(self.root, item, TODAY)
                text = (self.root / 'packages' / key / 'PKGBUILD').read_text()
                self.assertEqual(self.field(key, '_commit'), NEW)
                self.assertEqual(self.field(key, '_sha256'), 'd' * 64)
                self.assertEqual(self.field(key, 'pkgver'), f'{base}.r209910230220.{NEW[:11]}')
                self.assertEqual(item['package_version'], f'{epoch}{base}.r209910230220.{NEW[:11]}-1')
                self.assertNotIn(self.pins[key]['commit'], text)
                if key == 'fex-emu':
                    self.assertEqual(module.ci_inputs(['fex-emu']), {'packages.yml': {'packages': 'fex-emu'}})

    def test_aurora_speaker_upgrade_moves_commit_and_bumps_decimal_pkgrel(self):
        before_rel = self.field('aurora-speaker-upgrade', 'pkgrel')
        item = self.item('aurora-speaker-upgrade')
        module.update_recipe(self.root, item, TODAY)
        text = (self.root / 'packages' / 'aurora-speaker-upgrade' / 'PKGBUILD').read_text()
        self.assertEqual(self.field('aurora-speaker-upgrade', '_commit'), NEW)
        self.assertNotIn(self.pins['aurora-speaker-upgrade']['commit'], text)
        after_rel = self.field('aurora-speaker-upgrade', 'pkgrel')
        if '.' in before_rel:
            head, tail = before_rel.rsplit('.', 1)
            self.assertEqual(after_rel, f'{head}.{int(tail) + 1}')
        else:
            self.assertEqual(after_rel, str(int(before_rel) + 1))
        self.assertEqual(
            module.lib.alpm_vercmp(item['package_version'],
                                   f'{self.field("aurora-speaker-upgrade", "pkgver")}-{before_rel}'),
            1,
        )
        tracking = json.loads((ROOT / 'tracking.json').read_text())
        self.assertEqual(tracking['sources']['aurora-speaker-upgrade']['merge'], 'manual')

    def test_aurora_stub_tools_moves_apfs_pin_and_keeps_installer_pin(self):
        tracking = module.tl.load_tracking(ROOT)['sources']
        directory = self.root / 'packages/aurora-stub-tools'
        local_before = module.local_sources(directory)
        pkgver = self.field('aurora-stub-tools', 'pkgver')
        before_rel = int(self.field('aurora-stub-tools', 'pkgrel'))
        installer_commit = self.field('aurora-stub-tools', '_installer_commit')
        installer_sha256 = self.field('aurora-stub-tools', '_installer_sha256')
        installer_pin = dict(self.pins['aurora-stub-tools']['extra_sources']['aurora-installer'])
        raw_sources = (ROOT / 'sources.json').read_text()
        pins = json.loads(raw_sources)
        pins['aurora-stub-tools'].update(
            commit=NEW,
            source_url=f'https://codeload.github.com/aurora-silicon/apfs/tar.gz/{NEW}',
            archive_root=f'apfs-{NEW}',
            sha256='d' * 64,
        )
        updated_sources = module.tl.edit_pins_text(raw_sources, pins)
        self.assertEqual(json.loads(updated_sources)['aurora-stub-tools']['extra_sources']['aurora-installer'],
                         installer_pin)
        (self.root / 'sources.json').write_text(updated_sources)
        item = {'key': 'aurora-stub-tools', 'old': self.pins['aurora-stub-tools']['commit'],
                'new': NEW, 'new_date': '2099-10-23T02:20:18Z'}
        module.update_recipe(self.root, item, TODAY)
        text = (directory / 'PKGBUILD').read_text()
        self.assertEqual(tracking['aurora-stub-tools']['merge'], 'manual')
        self.assertEqual(self.field('aurora-stub-tools', '_commit'), NEW)
        self.assertEqual(self.field('aurora-stub-tools', '_sha256'), 'd' * 64)
        self.assertEqual(self.field('aurora-stub-tools', '_installer_commit'), installer_commit)
        self.assertEqual(self.field('aurora-stub-tools', '_installer_sha256'), installer_sha256)
        self.assertEqual(self.field('aurora-stub-tools', 'pkgver'), pkgver)
        self.assertEqual(int(self.field('aurora-stub-tools', 'pkgrel')), before_rel + 1)
        self.assertEqual(item['package_version'], f'{pkgver}-{before_rel + 1}')
        self.assertNotIn(self.pins['aurora-stub-tools']['commit'], text)
        self.assertEqual(module.local_sources(directory), local_before)
        self.assertTrue(any(re.fullmatch(pattern, 'packages/aurora-stub-tools/PKGBUILD')
                            for pattern in module.PATCH_PATHS))

    def test_aurora_stub_tools_requires_sha256_assignment(self):
        pkgbuild = self.root / 'packages/aurora-stub-tools/PKGBUILD'
        pkgbuild.write_text(re.sub(r'^_sha256=.*\n', '', pkgbuild.read_text(), flags=re.M))
        with self.assertRaisesRegex(ValueError, 'expected one _sha256 assignment'):
            module.update_recipe(self.root, self.item('aurora-stub-tools'), TODAY)

    def test_tracked_sources_have_recipes(self):
        tracking = json.loads((ROOT / 'tracking.json').read_text())
        self.assertEqual(set(tracking['sources']), set(module.RECIPES))
        self.assertTrue(set(tracking['sources']).issubset(set(self.pins)))
        for name in module.RECIPES.values():
            self.assertTrue((ROOT / 'packages' / name / 'PKGBUILD').is_file())

    def test_every_tracked_source_has_working_recipe_adapter(self):
        tracking = json.loads((ROOT / 'tracking.json').read_text())['sources']
        for key in sorted(tracking):
            with self.subTest(key=key):
                extra = {}
                if key == 'mesa-aurora':
                    extra = self.mesa_release()
                elif key == 'kernel-aurora':
                    extra = {'payload': kernel_payload('7.9.0-rc1-aurora1')}
                item = self.item(key, **extra)
                module.update_recipe(self.root, item, TODAY)
                recipe = module.RECIPES[key]
                self.assertEqual(self.field(recipe, '_commit'), NEW)
                self.assertTrue(any(re.fullmatch(pattern, f'packages/{recipe}/PKGBUILD')
                                    for pattern in module.PATCH_PATHS))


if __name__ == '__main__':
    unittest.main()
