"""MAIR-1490: the cargo target cache of docker-release (Rust images, release-dev only).

The dependency layer of a Rust image seeds itself from a BuildKit cache mount. On a CI runner the
mount lives as long as the builder, so docker-release carries it through the Actions cache, only when
`Cargo.lock` changed since the last saved cache."""
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[4]
ACTION = ROOT / 'actions/release/docker-release/action.yml'
DANCE = 'reproducible-containers/buildkit-cache-dance@'
CACHE_STEPS = ('cargo_cache_key', 'cargo_cache_lookup')


def load(path):
    return yaml.safe_load(path.read_text())


class CargoTargetCacheTest(unittest.TestCase):
    def setUp(self):
        self.action = load(ACTION)
        self.steps = self.action['runs']['steps']

    def step(self, predicate):
        matches = [index for index, step in enumerate(self.steps) if predicate(step)]
        self.assertEqual(len(matches), 1, 'expected exactly one matching step')
        return matches[0], self.steps[matches[0]]

    def test_off_by_default(self):
        self.assertEqual(self.action['inputs']['cargo_target_cache']['default'], '')

    def test_every_cache_step_needs_the_input_and_the_dev_stage(self):
        _, key = self.step(lambda s: s.get('id') == 'cargo_cache_key')
        self.assertIn("inputs.stage == 'dev'", key['if'])
        self.assertIn("inputs.cargo_target_cache != ''", key['if'])
        for step in self.steps:
            uses = step.get('uses', '')
            if uses.startswith(('actions/cache', DANCE)):
                self.assertIn("steps.cargo_cache_key.outputs.key != ''", step['if'], step['name'])

    def test_nothing_is_restored_nor_saved_when_this_lockfile_is_cached(self):
        _, lookup = self.step(lambda s: s.get('id') == 'cargo_cache_lookup')
        self.assertTrue(lookup['uses'].startswith('actions/cache/restore@'))
        self.assertIs(lookup['with']['lookup-only'], True)
        for step in self.steps:
            uses = step.get('uses', '')
            if uses.startswith(('actions/cache@', DANCE)):
                self.assertIn("steps.cargo_cache_lookup.outputs.cache-hit != 'true'", step['if'])

    def test_the_mount_is_extracted_before_the_cache_is_saved(self):
        # Post steps run in reverse order: the cache step must come before the dance, so that the
        # dance extracts the mount before actions/cache saves the folder.
        cache_index, cache = self.step(lambda s: s.get('uses', '').startswith('actions/cache@'))
        dance_index, _ = self.step(lambda s: s.get('uses', '').startswith(DANCE))
        build_index, _ = self.step(lambda s: s.get('id') == 'build')
        self.assertLess(cache_index, dance_index)
        self.assertLess(dance_index, build_index)
        self.assertEqual(cache['with']['restore-keys'], '${{ steps.cargo_cache_key.outputs.prefix }}')

    def test_the_key_is_cleaned_up_like_the_rust_caches(self):
        # MAIR-1488 keeps the newest `v0-rust-<family>-*` cache per ref and deletes the others.
        _, key = self.step(lambda s: s.get('id') == 'cargo_cache_key')
        self.assertRegex(key['run'], r'prefix="v0-rust-docker_target-\$\{CACHE_ID//-/_\}-')
        self.assertIn('[A-Za-z0-9_-]+', key['run'])

    def test_the_dance_and_its_image_are_pinned(self):
        _, dance = self.step(lambda s: s.get('uses', '').startswith(DANCE))
        self.assertRegex(dance['uses'], DANCE.replace('.', r'\.') + r'[0-9a-f]{40}$')
        self.assertRegex(dance['with']['utility-image'], r':[^@]+@sha256:[0-9a-f]{64}$')
        self.assertEqual(dance['with']['builder'], '${{ steps.buildx.outputs.name }}')
        cache_map = dance['with']['cache-map']
        for field in ('inputs.cargo_target_cache_path', 'inputs.cargo_target_cache', '"sharing": "locked"'):
            self.assertIn(field, cache_map)

    def test_apis_workflow_forwards_the_input(self):
        workflow = load(ROOT / '.github/workflows/APIs_cicd.yml')
        self.assertEqual(workflow[True]['workflow_call']['inputs']['cargo_target_cache']['default'], '')
        release = [s for s in workflow['jobs']['release-dev']['steps']
                   if s.get('uses', '').endswith('actions/release/docker-release')]
        self.assertEqual(len(release), 1)
        self.assertEqual(release[0]['with']['cargo_target_cache'], '${{ inputs.cargo_target_cache }}')
        self.assertIn("refs/heads/main", workflow['jobs']['release-dev']['if'])


if __name__ == '__main__':
    unittest.main()
