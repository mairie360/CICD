"""Prerelease versions of the service images (MAIR-1270)."""
import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prerelease = load(HERE / 'prerelease.py', 'prerelease')
compute = load(HERE.parents[0] / 'promote' / 'next-version' / 'prerelease_version.py', 'prerelease_version')


def run(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class VersionsTest(unittest.TestCase):
    def test_target_version_is_semantic_release_s_next_version(self):
        self.assertEqual(prerelease.target_version(True, '1.5.0', 'v1.4.0'), '1.5.0')

    def test_target_version_without_a_release_is_the_next_patch(self):
        self.assertEqual(prerelease.target_version(False, '', 'v1.4.0'), '1.4.1')

    def test_target_version_of_a_repo_without_release(self):
        self.assertEqual(prerelease.target_version(False, '', ''), '1.0.0')

    def test_bad_inputs_are_refused(self):
        for args in ((True, '1.5', 'v1.4.0'), (False, '', 'release-1'), (True, 'v1.5.0', '')):
            with self.subTest(args=args), self.assertRaises(ValueError):
                prerelease.target_version(*args)

    def test_prerelease_and_promotion(self):
        self.assertEqual(prerelease.prerelease('1.4.1', 'dev', 7), '1.4.1-dev.7')
        self.assertEqual(prerelease.promoted('1.4.1-dev.7', 'rc'), '1.4.1-rc.7')
        self.assertEqual(prerelease.parse_prerelease('1.4.1-rc.7'), ('1.4.1', 'rc', 7))
        for tag in ('dev-abc1234', '1.4.1', '1.4.1-dev', '1.4.1-beta.1', 'v1.4.1-dev.1', '1.4.1-dev.1x'):
            with self.subTest(tag=tag):
                self.assertIsNone(prerelease.parse_prerelease(tag))
        with self.assertRaises(ValueError):
            prerelease.prerelease('1.4', 'dev', 1)
        with self.assertRaises(ValueError):
            prerelease.prerelease('1.4.1', 'staging', 1)

    def test_semver_precedence(self):
        ordered = ['1.4.0', '1.4.1-dev.3', '1.4.1-dev.10', '1.4.1-rc.3', '1.4.1', '1.5.0-dev.11', '2.0.0']
        self.assertEqual(sorted(reversed(ordered), key=prerelease.version_key), ordered)


class CountsTest(unittest.TestCase):
    """N is the number of first-parent commits of main since the last release tag."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        git = lambda *a: run('git', *a, cwd=self.dir)
        git('init', '-q', '-b', 'main')
        git('config', 'user.email', 't@example.com')
        git('config', 'user.name', 't')
        git('commit', '-q', '--allow-empty', '-m', 'feat: first')
        git('tag', 'v1.4.0')
        git('commit', '-q', '--allow-empty', '-m', 'fix: one')
        # A merged branch counts as one first-parent commit.
        git('checkout', '-q', '-b', 'topic')
        git('commit', '-q', '--allow-empty', '-m', 'feat: a')
        git('commit', '-q', '--allow-empty', '-m', 'feat: b')
        git('checkout', '-q', 'main')
        git('merge', '-q', '--no-ff', '-m', 'feat: merge topic', 'topic')
        self.sha = git('rev-parse', 'HEAD')
        self.git = git

    def test_count_since_the_last_tag_follows_the_first_parent(self):
        self.assertEqual(prerelease.first_parent_count(self.sha, 'v1.4.0', cwd=self.dir), 2)
        self.assertEqual(prerelease.first_parent_count(self.sha, cwd=self.dir), 3)

    def test_candidate_counts_cover_every_possible_base(self):
        self.git('tag', 'v1.4.1', self.sha + '~1')
        self.assertEqual(prerelease.release_tags_merged(self.sha, cwd=self.dir), ['v1.4.1', 'v1.4.0'])
        self.assertEqual(prerelease.candidate_counts(self.sha, cwd=self.dir), {1, 2, 3})

    def test_dev_version_of_a_fix_then_a_feat(self):
        # Acceptance criterion of MAIR-1270: `fix` after v1.4.0 -> 1.4.1-dev.N, then `feat` -> 1.5.0-dev.N+1.
        fix = self.git('rev-parse', 'HEAD~1')
        out = compute.compute({'SHA': fix, 'PUBLISHED': 'true', 'NEXT_VERSION': '1.4.1', 'LAST_TAG': 'v1.4.0'},
                              cwd=self.dir)
        self.assertEqual(out, {'target_version': '1.4.1', 'count': '1', 'dev_version': '1.4.1-dev.1'})
        out = compute.compute({'SHA': self.sha, 'PUBLISHED': 'true', 'NEXT_VERSION': '1.5.0', 'LAST_TAG': 'v1.4.0'},
                              cwd=self.dir)
        self.assertEqual(out['dev_version'], '1.5.0-dev.2')

    def test_commits_that_release_nothing_still_get_a_patch_prerelease(self):
        out = compute.compute({'SHA': self.sha, 'PUBLISHED': 'false', 'NEXT_VERSION': '', 'LAST_TAG': 'v1.4.0'},
                              cwd=self.dir)
        self.assertEqual(out['dev_version'], '1.4.1-dev.2')


if __name__ == '__main__':
    unittest.main()
