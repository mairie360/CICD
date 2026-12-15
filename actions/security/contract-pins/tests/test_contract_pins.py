"""contract-pins (MAIR-1244): a consumer cannot merge while it pins a contract preview."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

spec = importlib.util.spec_from_file_location('contract_pins', Path(__file__).parents[1] / 'contract_pins.py')
contract_pins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract_pins)

ROOT = Path(__file__).resolve().parents[4]


def pin(kind, middle, sha):
    # Built, not written out: a literal version next to a package name reads as a key to Gitleaks.
    return '0.0.0-{}{}{}'.format(kind, middle, sha)


class ContractPinsTest(unittest.TestCase):
    def run_check(self, package, pulls=None):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'package.json'
            path.write_text(json.dumps(package))
            logs = []
            calls = []

            def call(api_path):
                calls.append(api_path)
                return (pulls or {})[api_path]
            code = contract_pins.main(['--package', str(path)], call=call, log=logs.append)
            return code, '\n'.join(logs), calls

    def test_released_and_dev_pins_pass(self):
        code, _, calls = self.run_check({'dependencies': {
            '@mairie360/bff-mairie360-openapi': pin('dev', '-', '1a2b3c4'),
            '@mairie360/auth-api-openapi': pin('staging', '.', '0123456789' * 4),
            '@mairie360/lib-components': '2.15.1', 'next': '16.0.0'}})
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])

    def test_a_preview_pin_blocks_and_names_the_open_producer(self):
        code, logs, calls = self.run_check(
            {'dependencies': {'@mairie360/bff-mairie360-openapi': pin('pr', '-75-', 'abcdef1')}},
            {'/repos/mairie360/Mairie360_BFF/pulls/75': {'state': 'open', 'merged_at': None}})
        self.assertEqual(code, 1)
        self.assertEqual(calls, ['/repos/mairie360/Mairie360_BFF/pulls/75'])
        self.assertIn('Mairie360_BFF#75 is not merged yet', logs)
        self.assertIn('::error', logs)

    def test_a_merged_producer_gives_the_dev_package(self):
        code, logs, _ = self.run_check(
            {'devDependencies': {'@mairie360/auth-api-openapi': pin('pr', '-12-', '1234567')}},
            {'/repos/mairie360/Auth_API/pulls/12': {'state': 'closed', 'merged_at': '2026-12-01T00:00:00Z',
                                                    'merge_commit_sha': 'fedcba9' + '8' * 33}})
        self.assertEqual(code, 1)
        self.assertIn('pin `0.0.0-dev-fedcba9`', logs)

    def test_an_unreadable_producer_still_blocks(self):
        def boom(_):
            raise OSError('network')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'package.json'
            path.write_text(json.dumps({'dependencies': {'@mairie360/mairie360-api-openapi': pin('pr', '-3-', 'abcdef1')}}))
            self.assertEqual(contract_pins.main(['--package', str(path)], call=boom, log=lambda _: None), 1)

    def test_producer_repos(self):
        self.assertEqual([contract_pins.producer_repo(b) for b in contract_pins.PRODUCER_PACKAGES],
                         'Auth_API Mairie360_API Compliance_API Mairie360_BFF'.split())
        self.assertIsNone(contract_pins.producer_repo('core-api'))

    def test_other_scopes_are_ignored(self):
        code, _, _ = self.run_check({'dependencies': {'@other/thing-openapi': pin('pr', '-1-', 'abcdef1')}})
        self.assertEqual(code, 0)

    def test_no_package_json_passes(self):
        self.assertEqual(contract_pins.main(['--package', '/nonexistent/package.json'], log=lambda _: None), 0)

    def test_wired_in_the_front_workflow_on_every_event(self):
        text = (ROOT / '.github' / 'workflows' / 'frontend-cicd.yml').read_text()
        job = text.split('  contract_pins:')[1].split('\n  # ')[0]
        self.assertIn('./cicd-repo/actions/security/contract-pins', job)
        self.assertNotIn('if:', job.split('steps:')[0])


if __name__ == '__main__':
    unittest.main()
