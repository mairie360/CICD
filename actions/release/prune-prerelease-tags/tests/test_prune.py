"""Tags removed after a prod release (MAIR-1270)."""
import importlib.util
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('prune', Path(__file__).resolve().parents[1] / 'prune.py')
prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune)

IMAGE = 'ghcr.io/mairie360/bff-email'
PLACEHOLDER = 'sha256:' + 'f' * 64
RELEASED = 'r' * 40
# Commits: a1 < a2 < released < after (first parent of main).
ANCESTORS = {'a1', 'a2', RELEASED}


class Registry:
    def __init__(self, tags):
        self.tags_ = dict(tags)
        self.moved = []

    def tags(self, image):
        return list(self.tags_)

    def revision(self, image, tag):
        return self.tags_[tag]

    def move_tag_to_placeholder(self, image, tag, note):
        self.moved.append(tag)
        return PLACEHOLDER


class Packages:
    def __init__(self, ok=True):
        self.ok = ok
        self.deleted = []

    def delete_digest(self, owner, name, digest):
        self.deleted.append((owner, name, digest))
        return self.ok


class PruneTest(unittest.TestCase):
    TAGS = {
        '1.4.0': 'a0', 'latest': RELEASED, 'dev': 'after', 'staging': RELEASED, '1.4.1': RELEASED,
        '1.4.1-dev.1': 'a1', '1.4.1-dev.2': 'a2', '1.4.1-dev.3': RELEASED, '1.4.1-rc.3': RELEASED,
        '1.4.0-dev.7': 'a1', '1.4.1-dev.4': 'after', '1.5.0-dev.5': 'after', '1.4.1-dev.9': None,
    }

    def run_prune(self, packages=None):
        self.registry = Registry(self.TAGS)
        self.packages = packages or Packages()
        return prune.prune([IMAGE], RELEASED, '1.4.1', self.registry, self.packages,
                           ancestor=lambda commit, sha: commit in ANCESTORS, log=lambda *a: None)

    def test_only_prerelease_tags_of_the_release_history_go(self):
        self.run_prune()
        self.assertEqual(sorted(self.registry.moved), ['1.4.0-dev.7', '1.4.1-dev.1', '1.4.1-dev.2', '1.4.1-dev.3',
                                                       '1.4.1-rc.3'])
        self.assertEqual(self.packages.deleted[0], ('mairie360', 'bff-email', PLACEHOLDER))

    def test_release_mobile_and_later_tags_stay(self):
        rows = dict(((tag, outcome) for _, tag, outcome in self.run_prune()))
        for tag in ('1.4.0', '1.4.1', 'latest', 'dev', 'staging', '1.5.0-dev.5'):
            self.assertNotIn(tag, self.registry.moved)
        self.assertTrue(rows['1.4.1-dev.4'].startswith('kept: built from after'))
        self.assertEqual(rows['1.4.1-dev.9'], 'kept: no revision label')

    def test_a_refused_deletion_still_removes_the_tag(self):
        rows = self.run_prune(Packages(ok=False))
        self.assertIn('placeholder', dict((t, o) for _, t, o in rows)['1.4.1-dev.3'])

    def test_the_version_must_be_a_release(self):
        with self.assertRaises(ValueError):
            prune.obsolete(['1.4.1-dev.1'], '1.4.1-rc.1')


class WiringTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[4]

    def test_promote_prod_prunes_last_without_failing_the_release(self):
        text = (self.ROOT / '.github' / 'workflows' / 'promote-prod.yml').read_text(encoding='utf-8')
        promote = text[text.index('\n  promote:\n'):text.index('\n  notify-cicd-failure:\n')]
        step = promote[promote.rindex('- name:', 0, promote.index('release/prune-prerelease-tags')):]
        self.assertIn('continue-on-error: true', step)
        # Last step of the job, after the release and the contract.
        self.assertNotIn('\n      - name:', step[step.index('uses: ./cicd-repo/actions/release/prune-prerelease-tags'):])
        self.assertIn('fetch-depth: 0', promote[:promote.index('Checkout CICD Tools')])


if __name__ == '__main__':
    unittest.main()
