"""deploy-snapshot.yml calls a channel live only once the public site serves what it deployed."""
import contextlib
import hashlib
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


site = module('served_channel_site', 'scripts/channel-site.py')
URL = 'https://aurorasilicon.org/alarm-aurora'
NAMES = ('aurora.db', 'aurora.db.sig', 'aurora.db.tar.gz', 'aurora.db.tar.gz.sig',
         'aurora.files', 'aurora.files.sig')


def write_site(directory, snapshot, edge=False):
    """A deployed site's metadata: testing (and edge) databases and channels.json."""
    channels = {'testing': 'aurora'} | ({'edge': 'aurora-edge'} if edge else {})
    for channel, name in channels.items():
        feed = directory / channel / 'aarch64'
        feed.mkdir(parents=True)
        for file in NAMES:
            (feed / file.replace('aurora', name, 1)).write_bytes(f'{snapshot} {channel} {file}'.encode())
    (directory / 'channels.json').write_text(f'{{"snapshot": "{snapshot}"}}\n')
    return directory


class ServedCheckTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)

    def public(self, fresh, stale, flips_after, stale_files=(), stale_plain_polls=0):
        """A fake public site serving stale's bytes until flips_after reads of aurora.db, then fresh's.

        stale_files keep stale's bytes stale_plain_polls more reads after the flip, and only
        through the cache (a cache that refreshed the database before its signature)."""
        reads = {'db': 0, 'late': 0}
        log = []

        def fetch(url, bust=False):
            self.assertTrue(url.startswith(URL + '/'), url)
            path = url[len(URL) + 1:]
            log.append((path, bust))
            if path == 'testing/aarch64/aurora.db':
                reads['db'] += 1
            source = fresh if reads['db'] > flips_after else stale
            if path in stale_files and not bust:
                reads['late'] += 1
                if reads['late'] <= stale_plain_polls:
                    source = stale
            file = source / path
            return file.read_bytes() if file.exists() else None
        return fetch, log

    def wait(self, deployed, fetch, wait=300):
        clock = {'now': 0.0}

        def sleep(seconds):
            clock['now'] += seconds
        with contextlib.redirect_stderr(io.StringIO()):
            result = site.check_served(deployed, URL, wait=wait, interval=30, fetch=fetch,
                                       sleep=sleep, clock=lambda: clock['now'])
        return result, clock['now']

    def test_a_deployment_is_live_only_when_the_public_site_serves_it(self):
        stale = write_site(self.work / 'stale', 'testing-20261215.1')
        fresh = write_site(self.work / 'fresh', 'testing-20261216.1')
        fetch, log = self.public(fresh, stale, flips_after=4)
        result, waited = self.wait(fresh, fetch)
        expected = {path: hashlib.sha256((fresh / path).read_bytes()).hexdigest()
                    for path in ['channels.json', *(f'testing/aarch64/{name}' for name in NAMES)]}
        self.assertEqual(result, expected)
        self.assertEqual(waited, 120)
        # Each file is read through the cache and past it.
        self.assertIn(('testing/aarch64/aurora.db.sig', False), log)
        self.assertIn(('testing/aarch64/aurora.db.sig', True), log)

    def test_a_new_database_with_a_cached_old_signature_is_not_live(self):
        stale = write_site(self.work / 'stale', 'old')
        fresh = write_site(self.work / 'fresh', 'new')
        fetch, _ = self.public(fresh, stale, flips_after=0, stale_files={'testing/aarch64/aurora.db.sig'},
                               stale_plain_polls=2)
        result, waited = self.wait(fresh, fetch)
        self.assertIn('testing/aarch64/aurora.db.sig', result)
        self.assertEqual(waited, 60)

    def test_past_the_cache_must_match_too(self):
        fresh = write_site(self.work / 'fresh', 'new')
        stale = write_site(self.work / 'stale', 'old')

        def fetch(url, bust=False):
            path = url[len(URL) + 1:]
            return ((stale if bust else fresh) / path).read_bytes()
        with self.assertRaisesRegex(SystemExit, 'past the cache serves'):
            self.wait(fresh, fetch, wait=60)

    def test_a_deployment_the_public_site_never_serves_fails(self):
        stale = write_site(self.work / 'stale', 'old')
        fresh = write_site(self.work / 'fresh', 'new', edge=True)
        fetch, _ = self.public(fresh, stale, flips_after=10 ** 6)
        with self.assertRaisesRegex(SystemExit, 'does not serve this deployment yet') as refused:
            self.wait(fresh, fetch, wait=120)
        # The edge overlay the old site never had answers 404.
        self.assertIn('edge/aarch64/aurora-edge.db serves nothing (404)', str(refused.exception))

    def test_an_unreadable_public_site_is_retried_then_fails(self):
        fresh = write_site(self.work / 'fresh', 'new')

        def fetch(url, bust=False):
            raise OSError('connection reset')
        with self.assertRaisesRegex(SystemExit, 'cannot read .*connection reset'):
            self.wait(fresh, fetch, wait=60)

    def test_metadata_without_a_signed_database_is_refused(self):
        fresh = write_site(self.work / 'fresh', 'new')
        (fresh / 'testing/aarch64/aurora.db.sig').unlink()
        with self.assertRaisesRegex(SystemExit, r'no aurora\.db\.sig'):
            site.served_files(fresh)
        with self.assertRaisesRegex(SystemExit, 'holds no channel metadata'):
            site.served_files(self.work / 'empty')

    def test_only_https_is_fetched(self):
        with self.assertRaisesRegex(SystemExit, 'not https'):
            site.public_get('http://aurorasilicon.org/alarm-aurora/channels.json')


class WorkflowTests(unittest.TestCase):
    def test_the_deploy_job_waits_for_the_public_site_before_recording(self):
        text = (ROOT / '.github/workflows/deploy-snapshot.yml').read_text()
        assemble, rest = text.split('\n  deploy:\n', 1)
        deploy, record = rest.split('\n  record:\n', 1)
        upload = assemble.split('name: served-metadata', 1)[1]
        self.assertIn('site/channels.json', upload)
        self.assertIn('if-no-files-found: error', upload)
        pages = deploy.index('uses: actions/deploy-pages@')
        self.assertGreater(deploy.index('name: served-metadata'), pages)
        self.assertGreater(deploy.index('scripts/channel-site.py served --site'), pages)
        self.assertIn("if: always() && needs.deploy.result == 'success'", record)

if __name__ == '__main__':
    unittest.main()
