import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import list_modules  # noqa: E402

ROOT = HERE.parents[3]


def repo_with(script):
    tmp = tempfile.TemporaryDirectory()
    if script is not None:
        os.makedirs(os.path.join(tmp.name, 'scripts'))
        with open(os.path.join(tmp.name, 'scripts', 'test-modules.sh'), 'w') as handle:
            handle.write(script)
    return tmp


class ListModulesTest(unittest.TestCase):
    """MAIR-1406: one gate job per module, one single pass for a repo without a listing."""

    def test_a_repo_without_listing_keeps_one_single_pass(self):
        with repo_with(None) as repo:
            self.assertEqual(list_modules.list_modules(repo, 'zap'), ['all'])

    def test_the_listing_gives_one_module_per_line_per_kind(self):
        script = 'if [ "$1" = zap ]; then printf "core\\n\\nproject\\ncore\\n"; else echo server; fi\n'
        with repo_with(script) as repo:
            self.assertEqual(list_modules.list_modules(repo, 'zap'), ['core', 'project'])
            self.assertEqual(list_modules.list_modules(repo, 'k6'), ['server'])

    def test_an_empty_listing_skips_the_gate(self):
        with repo_with('exit 0\n') as repo:
            self.assertEqual(list_modules.list_modules(repo, 'k6'), [])

    def test_a_failing_listing_fails_the_promotion(self):
        with repo_with('exit 3\n') as repo:
            with self.assertRaises(SystemExit):
                list_modules.list_modules(repo, 'zap')

    def test_an_invalid_or_reserved_name_is_refused(self):
        for name in ('Core', 'core;rm', 'all'):
            with self.subTest(name=name), repo_with('echo "{}"\n'.format(name)) as repo:
                with self.assertRaises(SystemExit):
                    list_modules.list_modules(repo, 'zap')

    def test_the_outputs_are_json_arrays(self):
        with repo_with('echo core\n') as repo, tempfile.NamedTemporaryFile('r') as out:
            subprocess.run([sys.executable, str(HERE.parent / 'list_modules.py'), repo],
                           env=dict(os.environ, GITHUB_OUTPUT=out.name), check=True, stdout=subprocess.DEVNULL)
            self.assertEqual(out.read(), 'zap=["core"]\nk6=["core"]\n')


class MatrixWiringTest(unittest.TestCase):
    """MAIR-1406: the ZAP and k6 gates of promote-staging are a matrix over the listed modules."""

    def job(self, text, name):
        start = text.index('\n  {}:\n'.format(name))
        following = re.search(r'\n  [a-z_-]+:\n', text[start + 1:])
        return text[start:start + 1 + following.start()] if following else text[start:]

    def setUp(self):
        self.text = (ROOT / '.github' / 'workflows' / 'promote-staging.yml').read_text()

    def test_the_modules_job_lists_them_at_the_promoted_commit(self):
        body = self.job(self.text, 'modules')
        self.assertTrue('needs: resolve' in body)
        self.assertTrue('ref: ${{ needs.resolve.outputs.sha }}' in body)
        self.assertTrue('promote/test-modules' in body)

    def test_each_gate_runs_one_job_per_module_and_is_skipped_without_module(self):
        for job_name, kind in (('security_tests', 'zap'), ('performance_tests', 'k6')):
            with self.subTest(job=job_name):
                body = self.job(self.text, job_name)
                self.assertTrue('needs: [resolve, modules]' in body)
                self.assertTrue("needs.modules.outputs.{} != '[]'".format(kind) in body)
                self.assertTrue('module: ${{{{ fromJSON(needs.modules.outputs.{}) }}}}'.format(kind) in body)
                self.assertTrue('fail-fast: false' in body)
                self.assertTrue('${{ matrix.module }}' in self.job(self.text, job_name).split('\n')[1]
                                or '(${{ matrix.module }})' in body)
                self.assertTrue("TEST_MODULES: ${{ matrix.module != 'all' && matrix.module || '' }}" in body)

    def test_promote_waits_for_the_modules_and_accepts_a_skipped_gate(self):
        body = self.job(self.text, 'promote')
        self.assertTrue('modules' in body.split('needs:')[1].split('\n')[0])
        self.assertTrue("!contains(needs.*.result, 'failure')" in body)
        self.assertFalse("needs.security_tests.result == 'success'" in body)


if __name__ == '__main__':
    unittest.main()
