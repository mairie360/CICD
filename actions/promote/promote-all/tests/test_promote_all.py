"""promote-all (MAIR-1243): plan, dispatch and the one Deploiment change of a platform promotion."""
import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('promote_all', Path(__file__).parents[1] / 'promote_all.py')
promote_all = importlib.util.module_from_spec(spec)
spec.loader.exec_module(promote_all)

ROOT = Path(__file__).resolve().parents[4]
WORKFLOW = ROOT / '.github' / 'workflows' / 'promote-all.yml'


def sha(n):
    # Distinct short shas (the tags use the first 7 characters).
    return '{:07x}'.format(n + 0xa000000)[:7] + 'b' * 33


SHAS = {entry['repo']: sha(i + 1) for i, entry in enumerate(promote_all.REPOS)}

STAGING_VALUES = '''database:
  image:
    tag: "staging-0000000"
  secret:
    create: false

liquibase:
  image:
    tag: "staging-0000000"
  db:
    name: "mairie_db_staging"

APIs:
  instances:
    auth-api:
      image: { repository: ghcr.io/mairie360/auth-api, tag: "staging-0000000" }
    mairie360-api:
      image: { repository: ghcr.io/mairie360/mairie360-api, tag: "staging-0000000" }
BFFs:
  instances:
    mairie360-bff:
      image: { repository: ghcr.io/mairie360/bff-mairie360, tag: "staging-0000000" }
Fronts:
  instances:
    login-front:
      image: { repository: ghcr.io/mairie360/login-front, tag: "staging-0000000" }
    mairie360-front:
      image: { repository: ghcr.io/mairie360/mairie360-front, tag: "staging-0000000" }
'''


class FakeGitHub:
    """Answers the few GitHub REST paths the script calls, and records the dispatches."""

    def __init__(self, tags=None, commits=None, runs=None):
        self.tags = tags or {}
        self.commits = commits or {}
        self.runs = runs or {}
        self.dispatched = []

    def __call__(self, path, method='GET', body=None):
        match = re.match(r'^/repos/mairie360/(\w+)/(.*)$', path)
        repo, rest = match.group(1), match.group(2)
        if rest.startswith('commits?'):
            return self.commits[repo]
        if rest.startswith('tags?'):
            return self.tags.get(repo, []) if 'page=1' in rest else []
        if rest.endswith('/dispatches'):
            self.dispatched.append((repo, rest.split('/')[2], body))
            return {'workflow_run_id': 7}
        if rest.startswith('actions/runs/'):
            return self.runs.get(repo, {'status': 'completed', 'conclusion': 'success'})
        raise AssertionError('unexpected call ' + path)


class PlanTest(unittest.TestCase):
    def test_staging_dispatches_only_the_repos_without_their_staging_tag(self):
        published = {('auth-api', 'staging-' + SHAS['Auth_API'][:7])}
        entries = promote_all.plan('staging', FakeGitHub(), lambda image, tag: 'sha256:x' if (image, tag) in published else None, SHAS)
        actions = {e['repo']: e['action'] for e in entries}
        self.assertEqual(actions['Auth_API'], 'skip')
        self.assertEqual([r for r, a in actions.items() if a == 'promote'],
                         [e['repo'] for e in promote_all.REPOS if e['repo'] != 'Auth_API'])

    def test_staging_needs_every_image_of_a_repo(self):
        published = {('database', 'staging-' + SHAS['Database'][:7])}  # liquibase-migrations missing
        entries = promote_all.plan('staging', FakeGitHub(), lambda image, tag: 'x' if (image, tag) in published else None, SHAS)
        database = next(e for e in entries if e['repo'] == 'Database')
        self.assertEqual(database['action'], 'promote')
        self.assertIn('liquibase-migrations', database['why'])

    def test_prod_skips_a_repo_whose_commit_already_has_a_release_tag(self):
        github = FakeGitHub(tags={'Mairie360_API': [
            {'name': 'v2.1.0', 'commit': {'sha': SHAS['Mairie360_API']}},
            {'name': 'v2.0.0', 'commit': {'sha': sha(999)}},
        ]})
        entries = promote_all.plan('prod', github, lambda *_: None, SHAS)
        actions = {e['repo']: e['action'] for e in entries}
        self.assertEqual(actions['Mairie360_API'], 'skip')
        self.assertEqual(list(actions.values()).count('skip'), 1)

    def test_default_commit_is_mains_newest_with_a_pipeline(self):
        commits = {repo: [
            {'sha': sha(500), 'commit': {'message': 'docs(release-journal): journal'}},
            {'sha': sha(501), 'commit': {'message': 'chore: bump [skip ci]'}},
            {'sha': value, 'commit': {'message': 'feat: something'}},
        ] for repo, value in SHAS.items()}
        entries = promote_all.plan('staging', FakeGitHub(commits=commits), lambda *_: None)
        self.assertEqual({e['repo']: e['sha'] for e in entries}, SHAS)

    def test_layers_follow_the_upstream_order(self):
        entries = promote_all.plan('staging', FakeGitHub(), lambda *_: None, SHAS)
        outputs = {k: [r['repo'] for r in json.loads(v)] for k, v in promote_all.layer_outputs(entries).items()}
        self.assertEqual(outputs, {
            'layer1': ['Database'],
            'layer2': ['Auth_API'],
            'layer3': ['Mairie360_API', 'Compliance_API'],
            'layer4': ['Mairie360_BFF'],
            'layer5': ['Login_Web_Service', 'Mairie360_Web_Service'],
        })

    def test_manifest_gives_the_commits(self):
        text = 'version: "1.2.0"\nrepos:\n' + ''.join(
            '  {}:\n    sha: {}\n    dev_tag: dev-{}\n    semver: null\n'.format(r, s, s[:7]) for r, s in SHAS.items())
        self.assertEqual(promote_all.parse_manifest(text), SHAS)
        with self.assertRaises(ValueError):
            promote_all.parse_manifest('version: "1.2.0"\nrepos:\n  Database:\n    sha: {}\n'.format(sha(1)))

    def test_same_repos_as_the_release_manifest_of_deploiment(self):
        # Deploiment's scripts/release-manifest.py REPOS, in promotion order.
        self.assertEqual([e['repo'] for e in promote_all.REPOS], (
            'Database Auth_API Mairie360_API Compliance_API Mairie360_BFF '
            'Login_Web_Service Mairie360_Web_Service').split())


class DispatchTest(unittest.TestCase):
    def test_dispatches_the_promotion_of_the_commit_and_waits(self):
        github = FakeGitHub(runs={'Auth_API': {'status': 'completed', 'conclusion': 'success'}})
        self.assertTrue(promote_all.dispatch('staging', 'Auth_API', SHAS['Auth_API'], github, sleep=lambda _: None, log=lambda _: None))
        self.assertEqual(github.dispatched, [('Auth_API', 'promote-staging.yml',
                                              {'ref': 'main', 'inputs': {'sha': SHAS['Auth_API']}, 'return_run_details': True})])

    def test_prod_uses_promote_prod(self):
        github = FakeGitHub()
        promote_all.dispatch('prod', 'Database', SHAS['Database'], github, sleep=lambda _: None, log=lambda _: None)
        self.assertEqual(github.dispatched[0][1], 'promote-prod.yml')

    def test_a_failed_promotion_fails(self):
        github = FakeGitHub(runs={'Mairie360_BFF': {'status': 'completed', 'conclusion': 'failure'}})
        self.assertFalse(promote_all.dispatch('staging', 'Mairie360_BFF', SHAS['Mairie360_BFF'], github, sleep=lambda _: None, log=lambda _: None))

    def test_waits_while_the_run_is_in_progress(self):
        states = iter([{'status': 'waiting'}, {'status': 'in_progress'}, {'status': 'completed', 'conclusion': 'success'}])
        github = FakeGitHub()
        github.runs = type('Runs', (), {'get': lambda self, repo, default: next(states)})()
        sleeps = []
        self.assertTrue(promote_all.dispatch('prod', 'Auth_API', SHAS['Auth_API'], github, sleep=sleeps.append, log=lambda _: None))
        self.assertEqual(len(sleeps), 2)


class DeploimentTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for env, text in (('staging', STAGING_VALUES), ('prod', STAGING_VALUES.replace('staging-0000000', '1.0.0'))):
            path = self.root / promote_all.VALUES[env]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def entries(self, skipped=()):
        return [{'repo': e['repo'], 'images': e['images'], 'layer': e['layer'], 'sha': SHAS[e['repo']],
                 'action': 'skip' if e['repo'] in skipped else 'promote', 'why': ''} for e in promote_all.REPOS]

    def test_staging_pins_every_promoted_tag_in_one_file(self):
        rows = promote_all.update_deploiment('staging', self.entries(skipped={'Auth_API'}), self.root, FakeGitHub())
        text = (self.root / promote_all.VALUES['staging']).read_text()
        for entry in promote_all.REPOS:
            tag = 'staging-' + SHAS[entry['repo']][:7]
            for image in entry['images']:
                if image != 'compliance-api':
                    self.assertIn(tag, text, image)
        # The database block and liquibase both move; compliance-api is not declared there.
        self.assertEqual(text.count('staging-' + SHAS['Database'][:7]), 2)
        self.assertIn(('Compliance_API', 'compliance-api', '-', 'staging-' + SHAS['Compliance_API'][:7],
                       'not declared in {}: left out'.format(promote_all.VALUES['staging'])), rows)
        # A repo already promoted still gets its tag pinned when the environment lags behind.
        self.assertIn('staging-' + SHAS['Auth_API'][:7], text)

    def test_a_second_run_changes_nothing(self):
        promote_all.update_deploiment('staging', self.entries(), self.root, FakeGitHub())
        rows = promote_all.update_deploiment('staging', self.entries(), self.root, FakeGitHub())
        self.assertFalse(any(row[4] == 'updated' for row in rows))

    def test_prod_pins_the_release_version_and_fills_the_manifest(self):
        tags = {e['repo']: [{'name': 'v2.{}.0'.format(i), 'commit': {'sha': SHAS[e['repo']]}}]
                for i, e in enumerate(promote_all.REPOS) if e['repo'] != 'Login_Web_Service'}
        manifest = self.root / 'releases' / '1.2.0.yaml'
        manifest.parent.mkdir()
        manifest.write_text('version: "1.2.0"\nrepos:\n' + ''.join(
            '  {}:\n    sha: {}\n    dev_tag: dev-{}\n    semver: null\n'.format(r, s, s[:7]) for r, s in SHAS.items()))
        rows = promote_all.update_deploiment('prod', self.entries(), self.root, FakeGitHub(tags=tags), 'releases/1.2.0.yaml')
        text = (self.root / promote_all.VALUES['prod']).read_text()
        self.assertIn('repository: ghcr.io/mairie360/auth-api, tag: "2.1.0"', text)
        self.assertIn('repository: ghcr.io/mairie360/login-front, tag: "1.0.0"', text)  # no release: kept
        self.assertTrue(any(r[0] == 'Login_Web_Service' and 'no release tag' in r[4] for r in rows))
        filled = manifest.read_text()
        self.assertIn('semver: "2.1.0"', filled)
        self.assertEqual(filled.count('semver: null'), 1)


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text()

    def test_manual_only(self):
        self.assertRegex(self.text, r'(?m)^on:\n  workflow_dispatch:')
        self.assertNotRegex(self.text, r'(?m)^  (push|pull_request|schedule):')

    def test_one_job_per_layer_in_order(self):
        for layer in promote_all.LAYERS:
            self.assertIn('layer{}:'.format(layer), self.text)
            if layer > 1:
                self.assertRegex(self.text, r'layer{}:\n(?:.*\n)*?    needs: \[plan, layer{}\]'.format(layer, layer - 1))

    def test_dry_run_dispatches_nothing_and_opens_no_pull_request(self):
        for layer in promote_all.LAYERS:
            block = re.split(r'(?m)^  layer{}:$'.format(layer), self.text)[1].split('\n  layer')[0]
            self.assertIn('!inputs.dry_run', block)
        pull = self.text.split('Open the Deploiment pull request')[1]
        self.assertIn('!inputs.dry_run', pull.split('run:')[0])

    def test_secrets_are_named_never_inherited(self):
        self.assertNotIn('secrets: inherit', self.text)
        self.assertIn('secrets.PROMOTE_APP_PK', self.text)

    def test_one_deploiment_pull_request(self):
        self.assertEqual(self.text.count('/pulls'), 1)


if __name__ == '__main__':
    unittest.main()
