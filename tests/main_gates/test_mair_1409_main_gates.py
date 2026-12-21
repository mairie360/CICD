"""The gates of a `main` push are opt-in and only the last push is tested."""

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
                             '${{ needs.release-dev.outputs.image }}@${{ needs.release-dev.outputs.digest }}', name)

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
        for name in ('integration_tests', 'security_performance_tests'):
            concurrency = self.jobs[name]['concurrency']
            self.assertIs(concurrency['cancel-in-progress'], True, name)
            groups.append(concurrency['group'])
            self.assertNotIn('strategy', self.jobs[name], name)
        self.assertEqual(len(set(groups)), 2)

    def test_it_runs_the_same_gate_actions_as_the_staging_promotion(self):
        staging = load('promote-staging.yml')['jobs']

        def actions(jobs, name):
            return [step['uses'] for step in jobs[name]['steps'] if step.get('uses', '').startswith('./')]

        for name in ('integration_tests', 'security_performance_tests'):
            self.assertEqual(actions(self.jobs, name), actions(staging, name), name)
            self.assertEqual(self.jobs[name].get('timeout-minutes'), staging[name].get('timeout-minutes'), name)

    def test_a_gate_never_swallows_its_failure(self):
        for name, job in self.jobs.items():
            self.assertNotIn('continue-on-error', job, name)
            for step in job['steps']:
                self.assertNotIn('continue-on-error', step, name)


class MergedZapK6JobTest(unittest.TestCase):
    """MAIR-1491: ZAP then k6 in one job, so a run holds one runner for both."""

    WORKFLOWS_WITH_GATES = ('promote-staging.yml', 'main-gates.yml')

    def steps(self, name):
        return load(name)['jobs']['security_performance_tests']['steps']

    def test_zap_and_k6_are_one_job_never_two_again(self):
        for name in self.WORKFLOWS_WITH_GATES:
            jobs = load(name)['jobs']
            self.assertIn('security_performance_tests', jobs, name)
            self.assertNotIn('security_tests', jobs, name)
            self.assertNotIn('performance_tests', jobs, name)
            self.assertNotIn('strategy', jobs['security_performance_tests'], name)

    def test_each_stack_plays_zap_then_k6_in_that_order(self):
        for name in self.WORKFLOWS_WITH_GATES:
            uses = [s['uses'] for s in self.steps(name) if s.get('uses', '').startswith('./cicd-repo/actions/')]
            for stack in ('apis', 'bffs', 'fronts'):
                order = [u for u in uses if u.endswith('/security/' + stack) or u.endswith('/performance/' + stack)]
                self.assertEqual(order, ['./cicd-repo/actions/security/' + stack,
                                         './cicd-repo/actions/performance/' + stack], (name, stack))

    def test_k6_still_runs_when_zap_failed_but_not_when_the_run_is_cancelled(self):
        for name in self.WORKFLOWS_WITH_GATES:
            for step in self.steps(name):
                if step.get('uses', '').startswith('./cicd-repo/actions/performance/'):
                    self.assertIn('!cancelled()', step['if'], name)
                if step.get('uses', '').startswith('./cicd-repo/actions/security/'):
                    self.assertNotIn('always()', step['if'], name)

    def test_the_logs_of_a_failed_zap_are_read_before_the_host_is_cleared(self):
        for name in self.WORKFLOWS_WITH_GATES:
            steps = self.steps(name)
            names = [s['name'] for s in steps]
            dump = names.index('Dump container logs (ZAP)')
            clear = names.index('Clear the Docker host between ZAP and k6')
            first_k6 = min(i for i, s in enumerate(steps) if s.get('uses', '').startswith('./cicd-repo/actions/performance/'))
            self.assertLess(dump, clear, name)
            self.assertLess(clear, first_k6, name)
            self.assertEqual(steps[dump]['if'], 'failure()', name)
            self.assertEqual(steps[-1]['name'], 'Dump container logs', name)
            self.assertEqual(steps[-1]['if'], 'failure()', name)

    def test_the_job_is_bounded_by_the_two_old_budgets_added(self):
        for name in self.WORKFLOWS_WITH_GATES:
            job = load(name)['jobs']['security_performance_tests']
            self.assertEqual(job['timeout-minutes'], "${{ inputs.stack == 'fronts' && 40 || 120 }}", name)
            for step in job['steps']:
                if step.get('uses', '').startswith('./cicd-repo/actions/') and 'fronts' not in step['uses']:
                    self.assertNotIn('timeout-minutes', step, name)

    def test_the_staging_promotion_waits_for_and_is_notified_of_the_merged_job(self):
        jobs = load('promote-staging.yml')['jobs']
        for name in ('promote', 'notify-cicd-failure'):
            self.assertIn('security_performance_tests', jobs[name]['needs'], name)
            self.assertNotIn('security_tests', jobs[name]['needs'], name)
            self.assertNotIn('performance_tests', jobs[name]['needs'], name)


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
        for name in ('integration_tests', 'security_performance_tests'):
            self.assertEqual(self.jobs[name]['needs'], 'latest', name)
            self.assertIn("needs.latest.outputs.newest == 'true'", self.jobs[name]['if'], name)
            self.assertNotIn('always()', self.jobs[name]['if'], name)


if __name__ == '__main__':
    unittest.main()
