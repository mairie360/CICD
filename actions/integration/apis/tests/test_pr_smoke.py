"""MAIR-1440: the pull request smoke of APIs_cicd.yml and the `smoke` input of integration/apis."""
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[4]


def load(path):
    return yaml.safe_load((ROOT / path).read_text())


class PrSmokeTest(unittest.TestCase):
    def setUp(self):
        self.workflow = load('.github/workflows/APIs_cicd.yml')
        self.job = self.workflow['jobs']['pr_smoke']
        self.action = load('actions/integration/apis/action.yml')

    def test_opt_in_input_defaults_to_off(self):
        # PyYAML reads the `on` key as True.
        inputs = self.workflow[True]['workflow_call']['inputs']
        self.assertIs(inputs['pr_smoke']['default'], False)

    def test_runs_on_same_repo_non_bot_pull_requests_only(self):
        condition = self.job['if']
        for part in ("inputs.pr_smoke", "github.event_name == 'pull_request'",
                     "head.repo.full_name == github.repository", "user.type != 'Bot'"):
            self.assertIn(part, condition)

    def test_read_only_and_builds_the_image_itself(self):
        self.assertEqual(self.job['permissions'], {'contents': 'read', 'packages': 'read'})
        step = next(s for s in self.job['steps'] if s.get('uses', '').endswith('actions/integration/apis'))
        self.assertEqual(step['with'], {'smoke': 'true'})  # no image_ref: IMAGE_REF stays empty

    def test_failure_is_notified_and_release_does_not_wait_for_it(self):
        self.assertIn('pr_smoke', self.workflow['jobs']['notify-cicd-failure']['needs'])
        self.assertNotIn('pr_smoke', self.workflow['jobs']['release-dev']['needs'])

    def test_action_exports_smoke_only_when_asked(self):
        inputs = self.action['inputs']
        self.assertFalse(inputs['image_ref']['required'])
        self.assertEqual(inputs['smoke']['default'], 'false')
        run = self.action['runs']['steps'][-1]['run']
        self.assertIn('export SMOKE=1', run)


if __name__ == '__main__':
    unittest.main()
