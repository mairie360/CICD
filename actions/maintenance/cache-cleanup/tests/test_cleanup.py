"""cache-cleanup (MAIR-1488): which GitHub Actions caches go, the workflow's permissions, and the
GHCR image cache of docker-release that the GHCR clients never read."""
import importlib.util
import io
import unittest
import urllib.error
from pathlib import Path

import yaml

HERE = Path(__file__).resolve()
ROOT = HERE.parents[4]
ACTIONS = ROOT / 'actions'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cleanup = load('cleanup', HERE.parents[1] / 'cleanup.py')

LOCK1, LOCK2 = '1a2b3c4d', '9f8e7d6c'
SHA256 = 'ab' * 32


def cache(id_, key, ref='refs/heads/main', accessed='2026-12-10T00:00:00Z', size=1_000_000):
    return {'id': id_, 'key': key, 'ref': ref, 'last_accessed_at': accessed,
            'created_at': accessed, 'size_in_bytes': size}


class FamilyTest(unittest.TestCase):
    def test_the_trailing_hashes_are_the_lockfile_not_the_job(self):
        self.assertEqual(cleanup.family('v0-rust-lint-Linux-x64-{}-{}'.format(LOCK1, LOCK2)), 'v0-rust-lint-Linux-x64')
        self.assertEqual(cleanup.family('v0-rust-unit_test-Linux-x64-{}'.format(LOCK1)), 'v0-rust-unit_test-Linux-x64')
        self.assertEqual(cleanup.family('node-modules-Linux-node24.22.1-' + SHA256), 'node-modules-Linux-node24.22.1')
        self.assertEqual(cleanup.family('node-cache-Linux-x64-npm-' + SHA256), 'node-cache-Linux-x64-npm')

    def test_only_the_rust_and_npm_caches_are_targeted(self):
        for key in ('v0-rust-build-Linux-x64-' + LOCK1, 'node-cache-Linux-x64-npm-' + SHA256,
                    'node-modules-Linux-node24-' + SHA256):
            self.assertTrue(cleanup.is_targeted(key), key)
        for key in ('buildkit-blob-1-sha256:' + SHA256, 'index-buildkit-1-mairie360-api',
                    'gdpr-contract-ai-' + SHA256, 'rgaa-ai-verdicts-' + LOCK1, 'node-modules-buildkit-x'):
            self.assertFalse(cleanup.is_targeted(key), key)


class DailyTest(unittest.TestCase):
    def test_keeps_the_most_recent_cache_per_job_and_per_ref(self):
        caches = [
            cache(1, 'v0-rust-lint-Linux-x64-' + LOCK1, accessed='2026-12-01T00:00:00Z'),
            cache(2, 'v0-rust-lint-Linux-x64-' + LOCK2, accessed='2026-12-09T00:00:00Z'),
            cache(3, 'v0-rust-build-Linux-x64-' + LOCK1, accessed='2026-12-02T00:00:00Z'),  # another job
            cache(4, 'v0-rust-lint-Linux-x64-' + LOCK1, ref='refs/heads/renovate/x', accessed='2026-12-01T00:00:00Z'),
        ]
        delete, kept = cleanup.daily(caches, open_pulls=set())
        self.assertEqual([c['id'] for c in delete], [1])
        self.assertEqual([c['id'] for c in kept], [2, 3, 4])

    def test_closed_pull_requests_lose_their_caches_open_ones_keep_their_newest(self):
        caches = [
            cache(1, 'node-modules-Linux-node24-' + SHA256, ref='refs/pull/37/merge'),  # closed
            cache(2, 'v0-rust-lint-Linux-x64-' + LOCK1, ref='refs/pull/37/head'),  # closed
            cache(3, 'node-modules-Linux-node24-' + SHA256, ref='refs/pull/40/merge', accessed='2026-12-01T00:00:00Z'),
            cache(4, 'node-modules-Linux-node24-' + 'cd' * 32, ref='refs/pull/40/merge', accessed='2026-12-05T00:00:00Z'),
            cache(5, 'v0-rust-lint-Linux-x64-' + LOCK1, ref='refs/pull/40/merge'),
        ]
        delete, kept = cleanup.daily(caches, open_pulls={40})
        self.assertEqual([c['id'] for c in delete], [1, 2, 3])
        self.assertEqual([c['id'] for c in kept], [4, 5])

    def test_buildkit_and_other_caches_are_never_touched(self):
        caches = [
            cache(1, 'buildkit-blob-1-sha256:' + SHA256, accessed='2026-01-01T00:00:00Z'),
            cache(2, 'buildkit-blob-1-sha256:' + 'cd' * 32, accessed='2026-12-01T00:00:00Z'),
            cache(3, 'index-buildkit-1-api', ref='refs/pull/5/merge'),
            cache(4, 'gdpr-contract-ai-' + SHA256, ref='refs/pull/5/merge'),
        ]
        delete, kept = cleanup.daily(caches, open_pulls=set())
        self.assertEqual(delete, [])
        self.assertEqual(kept, [])

    def test_ties_keep_the_newest_id(self):
        caches = [cache(7, 'node-cache-Linux-x64-npm-' + SHA256), cache(9, 'node-cache-Linux-x64-npm-' + 'cd' * 32)]
        delete, kept = cleanup.daily(caches, open_pulls=set())
        self.assertEqual(([c['id'] for c in delete], [c['id'] for c in kept]), ([7], [9]))


class PullRequestTest(unittest.TestCase):
    def test_only_the_refs_of_the_closed_pull_request(self):
        caches = [
            cache(1, 'node-modules-Linux-node24-' + SHA256, ref='refs/pull/12/merge'),
            cache(2, 'v0-rust-lint-Linux-x64-' + LOCK1, ref='refs/pull/12/head'),
            cache(3, 'node-modules-Linux-node24-' + SHA256, ref='refs/pull/120/merge'),
            cache(4, 'node-modules-Linux-node24-' + SHA256, ref='refs/heads/main'),
            cache(5, 'buildkit-blob-1-sha256:' + SHA256, ref='refs/pull/12/merge'),
        ]
        self.assertEqual([c['id'] for c in cleanup.for_pull_request(caches, 12)], [1, 2])


class FakeApi:
    def __init__(self, caches, pulls=(), refuse=(), fail_listing=False):
        self.caches, self.pulls, self.refuse = caches, list(pulls), set(refuse)
        self.fail_listing = fail_listing
        self.deleted, self.calls = [], []

    def __call__(self, path, method='GET'):
        self.calls.append((method, path))
        if method == 'DELETE':
            cache_id = int(path.rsplit('/', 1)[1])
            assert path == '/repos/mairie360/Auth_API/actions/caches/{}'.format(cache_id), path
            if cache_id in self.refuse:
                raise urllib.error.HTTPError(path, 403, 'forbidden', {}, io.BytesIO())
            self.deleted.append(cache_id)
            return None
        if self.fail_listing:
            raise urllib.error.HTTPError(path, 500, 'boom', {}, io.BytesIO())
        if path.startswith('/repos/mairie360/Auth_API/actions/caches?'):
            return {'total_count': len(self.caches), 'actions_caches': self.caches}
        if path.startswith('/repos/mairie360/Auth_API/pulls?state=open&'):
            return [{'number': n} for n in self.pulls]
        raise AssertionError(path)


class MainTest(unittest.TestCase):
    CACHES = [
        cache(1, 'v0-rust-lint-Linux-x64-' + LOCK1, accessed='2026-12-01T00:00:00Z'),
        cache(2, 'v0-rust-lint-Linux-x64-' + LOCK2, accessed='2026-12-09T00:00:00Z'),
        cache(3, 'node-modules-Linux-node24-' + SHA256, ref='refs/pull/8/merge'),
    ]

    def test_daily_run_deletes(self):
        fake = FakeApi(self.CACHES, pulls=[])
        self.assertEqual(cleanup.main(['--repo', 'mairie360/Auth_API', '--daily'], call=fake), 0)
        self.assertEqual(fake.deleted, [1, 3])

    def test_plan_mode_deletes_nothing(self):
        fake = FakeApi(self.CACHES, pulls=[])
        self.assertEqual(cleanup.main(['--repo', 'mairie360/Auth_API', '--daily', '--dry-run'], call=fake), 0)
        self.assertEqual(fake.deleted, [])
        self.assertFalse([c for c in fake.calls if c[0] == 'DELETE'])

    def test_pull_request_mode_never_reads_the_pull_requests(self):
        fake = FakeApi(self.CACHES)
        self.assertEqual(cleanup.main(['--repo', 'mairie360/Auth_API', '--pr', '8'], call=fake), 0)
        self.assertEqual(fake.deleted, [3])
        self.assertFalse([c for c in fake.calls if '/pulls' in c[1]])

    def test_a_refused_deletion_fails_the_daily_run_not_the_close(self):
        self.assertEqual(cleanup.main(['--repo', 'mairie360/Auth_API', '--daily'], call=FakeApi(self.CACHES, refuse={1})), 1)
        self.assertEqual(cleanup.main(['--repo', 'mairie360/Auth_API', '--pr', '8'], call=FakeApi(self.CACHES, refuse={3})), 0)

    def test_a_listing_error_is_reported(self):
        self.assertEqual(cleanup.main(['--repo', 'mairie360/Auth_API', '--daily'], call=FakeApi([], fail_listing=True)), 2)

    def test_a_malformed_repository_is_refused(self):
        self.assertEqual(cleanup.main(['--repo', 'mairie360/x;rm', '--daily'], call=FakeApi([])), 2)


class WorkflowTest(unittest.TestCase):
    """The workflow only gets the scopes the deletion needs, and never runs the pull request's code."""

    def setUp(self):
        self.text = (ROOT / '.github' / 'workflows' / 'cache-cleanup.yml').read_text(encoding='utf-8')
        self.workflow = yaml.safe_load(self.text)

    def test_permissions_are_read_only_but_the_cache_deletion(self):
        self.assertEqual(self.workflow['permissions'], {'contents': 'read'})
        jobs = self.workflow['jobs']
        self.assertEqual(list(jobs), ['cleanup'])
        self.assertEqual(jobs['cleanup']['permissions'],
                         {'contents': 'read', 'actions': 'write', 'pull-requests': 'read'})

    def test_only_this_repositorys_actions_are_checked_out(self):
        steps = self.workflow['jobs']['cleanup']['steps']
        checkouts = [s for s in steps if str(s.get('uses', '')).startswith('actions/checkout@')]
        self.assertEqual(len(checkouts), 1)
        self.assertEqual(checkouts[0]['with']['repository'], 'mairie360/CICD')
        self.assertEqual(checkouts[0]['with']['sparse-checkout'], 'actions')
        self.assertFalse(checkouts[0]['with']['persist-credentials'])
        self.assertNotIn('pull_request.head', self.text)

    def test_only_the_run_token_is_used(self):
        secrets = set(__import__('re').findall(r'secrets\.([A-Z_]+)', self.text))
        self.assertEqual(secrets, {'GITHUB_TOKEN'})

    def test_a_closed_pull_request_cleans_its_own_refs(self):
        step = self.workflow['jobs']['cleanup']['steps'][-1]
        self.assertEqual(step['uses'], './cicd-repo/actions/maintenance/cache-cleanup')
        self.assertIn("github.event.action == 'closed'", step['with']['pr_number'])
        self.assertIn('github.event.pull_request.number', step['with']['pr_number'])


class ImageCacheTest(unittest.TestCase):
    """docker-release keeps its layer cache in GHCR (`buildcache`), never in the GitHub cache."""

    def test_docker_release_uses_the_registry_cache(self):
        action = yaml.safe_load((ACTIONS / 'release' / 'docker-release' / 'action.yml').read_text(encoding='utf-8'))
        builds = [s for s in action['runs']['steps'] if str(s.get('uses', '')).startswith('docker/build-push-action@')]
        self.assertEqual(len(builds), 2)
        for step in builds:
            with self.subTest(step=step['name']):
                image = step['with']['tags'].rsplit(':${{', 1)[0]
                self.assertNotIn('type=gha', step['with']['cache-from'] + step['with']['cache-to'])
                self.assertEqual(step['with']['cache-from'], 'type=registry,ref={}:buildcache'.format(image))
                self.assertTrue(step['with']['cache-to'].startswith('type=registry,ref={}:buildcache,'.format(image)))
                self.assertIn('ignore-error=true', step['with']['cache-to'])
                self.assertIn('mode=max', step['with']['cache-to'])

    def test_no_workflow_or_action_writes_an_image_cache_to_the_github_cache(self):
        for path in list((ROOT / '.github' / 'workflows').glob('*.yml')) + list(ACTIONS.glob('**/action.yml')):
            with self.subTest(path=path.name):
                self.assertNotIn('type=gha', path.read_text(encoding='utf-8'))


class BuildcacheTagTest(unittest.TestCase):
    """The GHCR clients only read prerelease tags: the `buildcache` tag is never promoted nor pruned."""

    def test_buildcache_is_no_prerelease_tag(self):
        prerelease = load('prerelease', ACTIONS / 'lib' / 'prerelease.py')
        self.assertIsNone(prerelease.parse_prerelease('buildcache'))

    def test_resolve_never_reads_the_buildcache_tag(self):
        resolve = load('resolve', ACTIONS / 'promote' / 'resolve' / 'resolve.py')

        class Registry:
            def tags(self, image):
                return ['buildcache', '1.2.0-dev.3', 'dev']

            def revision(self, image, tag):
                if tag != '1.2.0-dev.3':
                    raise AssertionError('read the label of ' + tag)
                return 'c' * 40

        images = resolve.Images(Registry())
        self.assertEqual(images.find('ghcr.io/mairie360/auth-api', 'c' * 40, 'dev', counts={3}), '1.2.0-dev.3')

    def test_prune_never_moves_the_buildcache_tag(self):
        prune = load('prune', ACTIONS / 'release' / 'prune-prerelease-tags' / 'prune.py')
        self.assertEqual(prune.obsolete(['buildcache', '1.2.0-rc.3', '1.2.0-dev.3', 'latest'], '1.2.0'),
                         ['1.2.0-rc.3', '1.2.0-dev.3'])


if __name__ == '__main__':
    unittest.main()
