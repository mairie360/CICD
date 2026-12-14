"""The gates of a `main` push are opt-in, per module, and only the last push is tested."""

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

WORKFLOWS = Path(__file__).parents[2] / '.github' / 'workflows'
CALLERS = {'APIs_cicd.yml': '${{ inputs.gates_stack }}', 'frontend-cicd.yml': 'fronts'}


def load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


def inputs_of(workflow):
    # PyYAML reads the `on:` key as the boolean True.
    return workflow[True]['workflow_call']['inputs']


class CallerTest(unittest.TestCase):
    def test_a_repo_without_the_option_keeps_its_pipeline(self):
        for name in CALLERS:
            workflow = load(name)
            self.assertIs(inputs_of(workflow)['main_gates']['default'], False, name)
            self.assertIn('inputs.main_gates', workflow['jobs']['main_gates']['if'], name)

    def test_the_gates_run_on_main_only_on_the_image_release_dev_published(self):
        for name, stack in CALLERS.items():
            job = load(name)['jobs']['main_gates']
            self.assertIn("github.ref == 'refs/heads/main'", job['if'], name)
            self.assertEqual(job['needs'], 'release-dev', name)
            self.assertEqual(job['uses'], './.github/workflows/main-gates.yml', name)
            self.assertEqual(job['with']['stack'], stack, name)
            self.assertEqual(job['with']['image_ref'],
                             '${{ needs.release-dev.outputs.image }}:dev-${{ needs.release-dev.outputs.sha_tag }}', name)

    def test_the_gates_do_not_delay_the_dev_release_and_their_failure_is_notified(self):
        for name in CALLERS:
            jobs = load(name)['jobs']
            self.assertNotIn('main_gates', jobs['release-dev']['needs'], name)
            self.assertIn('main_gates', jobs['notify-cicd-failure']['needs'], name)

    def test_the_bff_stack_is_selectable_in_the_api_pipeline(self):
        self.assertEqual(inputs_of(load('APIs_cicd.yml'))['gates_stack']['default'], 'apis')


class MainGatesTest(unittest.TestCase):
    def setUp(self):
        self.workflow = load('main-gates.yml')
        self.jobs = self.workflow['jobs']

    def test_it_tests_against_the_dev_neighbours(self):
        self.assertEqual(self.workflow['env'], {'UPSTREAM_TAG': 'dev'})

    def test_every_gate_is_cancelled_by_the_next_push_without_cancelling_its_siblings(self):
        groups = []
        for name in ('integration_tests', 'security_tests', 'performance_tests'):
            concurrency = self.jobs[name]['concurrency']
            self.assertIs(concurrency['cancel-in-progress'], True, name)
            groups.append(concurrency['group'])
            if 'strategy' in self.jobs[name]:
                self.assertIn('${{ matrix.module }}', concurrency['group'], name)
        self.assertEqual(len(set(groups)), 3)

    def test_it_runs_the_same_gate_actions_as_the_staging_promotion(self):
        staging = load('promote-staging.yml')['jobs']

        def actions(jobs, name):
            return [step['uses'] for step in jobs[name]['steps'] if step.get('uses', '').startswith('./')]

        for name in ('modules', 'integration_tests', 'security_tests', 'performance_tests'):
            self.assertEqual(actions(self.jobs, name), actions(staging, name), name)
            self.assertEqual(self.jobs[name].get('timeout-minutes'), staging[name].get('timeout-minutes'), name)

    def test_a_gate_never_swallows_its_failure(self):
        for name, job in self.jobs.items():
            self.assertNotIn('continue-on-error', job, name)
            for step in job['steps']:
                self.assertNotIn('continue-on-error', step, name)


class SupersededPushTest(unittest.TestCase):
    """An older push must never join the concurrency groups after a newer one."""

    def setUp(self):
        self.jobs = load('main-gates.yml')['jobs']

    def newest(self, tip, sha):
        script = self.jobs['latest']['steps'][0]['run']
        with tempfile.TemporaryDirectory() as tmp:
            gh = Path(tmp) / 'gh'
            gh.write_text('#!/bin/sh\necho {}\n'.format(tip))
            gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
            output = Path(tmp) / 'output'
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ['PATH'], GITHUB_SHA=sha, BRANCH='main',
                       GITHUB_REPOSITORY='mairie360/Auth_API', GITHUB_OUTPUT=str(output))
            subprocess.run(['bash', '-c', script], env=env, check=True, capture_output=True)
            return output.read_text().strip()

    def test_only_the_tip_of_the_branch_runs_the_gates(self):
        self.assertEqual(self.newest('abc', 'abc'), 'newest=true')
        self.assertEqual(self.newest('def', 'abc'), 'newest=false')

    def test_every_gate_waits_for_the_check(self):
        for name in ('modules', 'integration_tests'):
            self.assertEqual(self.jobs[name]['needs'], 'latest', name)
            self.assertIn("needs.latest.outputs.newest == 'true'", self.jobs[name]['if'], name)
        # ZAP and k6 are skipped with the module listing.
        for name in ('security_tests', 'performance_tests'):
            self.assertEqual(self.jobs[name]['needs'], 'modules', name)
            self.assertNotIn('always()', self.jobs[name]['if'], name)


if __name__ == '__main__':
    unittest.main()
