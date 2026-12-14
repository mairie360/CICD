"""contract-preview-cleanup (MAIR-1244): the previews of a closed pull request are deleted."""
import importlib.util
import io
import unittest
import urllib.error
from pathlib import Path

spec = importlib.util.spec_from_file_location('cleanup', Path(__file__).parents[1] / 'cleanup.py')
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)

ROOT = Path(__file__).resolve().parents[4]
BASE = '/orgs/mairie360/packages/npm/mairie360-api-openapi/versions'


class FakeRegistry:
    def __init__(self, versions, refuse=()):
        self.versions = versions
        self.refuse = set(refuse)
        self.deleted = []

    def __call__(self, path, method='GET'):
        if method == 'DELETE':
            version_id = int(path.rsplit('/', 1)[1])
            if version_id in self.refuse:
                raise urllib.error.HTTPError(path, 400, 'last version', {}, io.BytesIO())
            self.deleted.append(version_id)
            return None
        self.assert_listing(path)
        return self.versions

    @staticmethod
    def assert_listing(path):
        assert path.startswith(BASE + '?per_page=100&page='), path


class CleanupTest(unittest.TestCase):
    VERSIONS = [
        {'id': 1, 'name': '0.0.0-pr-12-abcdef1'},
        {'id': 2, 'name': '0.0.0-pr-12-1234567'},
        {'id': 3, 'name': '0.0.0-pr-120-abcdef1'},  # another pull request
        {'id': 4, 'name': '0.0.0-dev-abcdef1'},
        {'id': 5, 'name': '1.2.0'},
    ]

    def test_deletes_only_the_previews_of_the_pull_request(self):
        registry = FakeRegistry(self.VERSIONS)
        self.assertEqual(cleanup.cleanup('mairie360', 'mairie360-api-openapi', 12, registry, log=lambda _: None), 0)
        self.assertEqual(registry.deleted, [1, 2])

    def test_dry_run_deletes_nothing(self):
        registry = FakeRegistry(self.VERSIONS)
        logs = []
        cleanup.cleanup('mairie360', 'mairie360-api-openapi', 12, registry, dry_run=True, log=logs.append)
        self.assertEqual(registry.deleted, [])
        self.assertEqual(len(logs), 2)

    def test_a_refused_deletion_never_fails_the_close(self):
        registry = FakeRegistry(self.VERSIONS, refuse={1})
        logs = []
        self.assertEqual(cleanup.cleanup('mairie360', 'mairie360-api-openapi', 12, registry, log=logs.append), 0)
        self.assertEqual(registry.deleted, [2])
        self.assertTrue(any('::warning::' in line for line in logs))

    def test_a_package_never_published_is_fine(self):
        def missing(path, method='GET'):
            raise urllib.error.HTTPError(path, 404, 'not found', {}, io.BytesIO())
        self.assertEqual(cleanup.cleanup('mairie360', 'mairie360-api-openapi', 12, missing, log=lambda _: None), 0)

    def test_workflow_runs_on_close_with_packages_write(self):
        text = (ROOT / '.github' / 'workflows' / 'contract-preview-cleanup.yml').read_text()
        self.assertIn("github.event.action == 'closed'", text)
        self.assertIn('packages: write', text)

    def test_previews_are_published_by_pull_requests_only(self):
        text = (ROOT / '.github' / 'workflows' / 'APIs_cicd.yml').read_text()
        job = text.split('  contract_preview:')[1].split('\n  # ')[0]
        self.assertIn("github.event_name == 'pull_request'", job)
        self.assertIn('head.repo.full_name == github.repository', job)
        self.assertIn('dist_tag: pr', job)
        self.assertIn('0.0.0-pr-${PR_NUMBER}-${HEAD_SHA::7}', job)


if __name__ == '__main__':
    unittest.main()
