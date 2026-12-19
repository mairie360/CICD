"""OpenAPI contract packages versioned by their contract (MAIR-815).

openapi_package.py against the shared fake `npm` (folder registry), plus the wiring of the two
publish actions and the release-dev steps.
"""
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

LIB = Path(__file__).resolve().parents[1]
ACTIONS = LIB.parent
WORKFLOWS = ACTIONS.parent / '.github' / 'workflows'
SCRIPT = LIB / 'openapi_package.py'
NAME = '@mairie360/mairie360-api-openapi'

spec = importlib.util.spec_from_file_location('openapi_package', SCRIPT)
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)

SPEC = json.dumps({'openapi': '3.1.0', 'info': {'title': 'API', 'version': '1'},
                   'paths': {'/projects': {'get': {'operationId': 'list_projects'}}}}, indent=2)
# Same document, other key order and formatting.
SPEC_REFORMATTED = json.dumps({'paths': {'/projects': {'get': {'operationId': 'list_projects'}}},
                               'info': {'version': '1', 'title': 'API'}, 'openapi': '3.1.0'})
SPEC_CHANGED = json.dumps({'openapi': '3.1.0', 'info': {'title': 'API', 'version': '1'},
                           'paths': {'/projects': {'get': {'operationId': 'list_projects'}},
                                     '/tasks': {'get': {'operationId': 'list_tasks'}}}})


class HashTest(unittest.TestCase):
    def gen(self, orval='8.54.0', config=None):
        return package.generator(orval, 'publish-openapi-rust', config)

    def test_formatting_and_key_order_are_the_same_contract(self):
        self.assertEqual(package.contract_hash(SPEC, self.gen()), package.contract_hash(SPEC_REFORMATTED, self.gen()))

    def test_a_changed_contract_has_another_hash(self):
        self.assertNotEqual(package.contract_hash(SPEC, self.gen()), package.contract_hash(SPEC_CHANGED, self.gen()))

    def test_another_orval_version_has_another_hash(self):
        self.assertNotEqual(package.contract_hash(SPEC, self.gen('8.54.0')),
                            package.contract_hash(SPEC, self.gen('8.55.0')))

    def test_another_orval_config_has_another_hash(self):
        self.assertNotEqual(package.contract_hash(SPEC, self.gen(config='a')),
                            package.contract_hash(SPEC, self.gen(config='b')))

    def test_the_hash_names_its_algorithm(self):
        self.assertRegex(package.contract_hash(SPEC, self.gen()), r'^sha256:[0-9a-f]{64}$')

    def test_orval_must_be_an_exact_version(self):
        for version in ('', 'latest', '^8.54.0', '8'):
            with self.assertRaises(package.Failed):
                package.generator(version)

    def test_refuses_what_is_not_an_openapi_document(self):
        for text in ('not json', '[]', '{"title": "x"}'):
            with self.assertRaises(package.Failed):
                package.canonical(text)

    def test_a_hash_without_its_prefix_is_not_a_stored_hash(self):
        self.assertIsNone(package.stored_hash({'contractHash': 'a' * 64}))
        self.assertIsNone(package.stored_hash({}))
        self.assertIsNone(package.stored_hash(None))


class PublishTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = self.root / 'registry'
        self.registry.mkdir()
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        npm = bin_dir / 'npm'
        npm.write_text((LIB / 'tests' / 'fake_npm.py').read_text())
        npm.chmod(0o755)
        self.log = self.root / 'npm.log'
        self.work = self.root / 'repo'
        self.work.mkdir()
        (self.work / 'openapi.json').write_text(SPEC)
        (self.work / 'orval.config.js').write_text('module.exports = {};\n')
        self.env = {
            'PATH': '{}:{}'.format(bin_dir, os.environ['PATH']),
            'NPM_LOG': str(self.log),
            'REGISTRY': str(self.registry),
            'GITHUB_REPOSITORY_OWNER': 'Mairie360',
            'PACKAGE_NAME': 'mairie360-api',
            'VERSION': '1.4.1-dev.3',
            'DIST_TAG': 'dev',
            'SPEC_FILE': 'openapi.json',
            'ORVAL_VERSION': '8.54.0',
            'ORVAL_CONFIG': 'orval.config.js',
            'GENERATOR_LABEL': 'publish-openapi-rust',
            'SKIP_UNCHANGED': 'true',
            'PACKAGE_DIR': 'generated',
            'NODE_AUTH_TOKEN': 'token',
        }

    def run_step(self, command, **env):
        output = self.root / 'output-{}'.format(command)
        if output.exists():
            output.unlink()
        result = subprocess.run([sys.executable, '-I', str(SCRIPT), command], cwd=self.work,
                                env={**self.env, 'GITHUB_OUTPUT': str(output), **env}, capture_output=True, text=True)
        values = dict(line.split('=', 1) for line in output.read_text().splitlines()) if output.exists() else {}
        return result, values

    def release(self, **env):
        """What the action does: decide, then (orval +) publish when it says so."""
        result, decided = self.run_step('decide', **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        if decided['publish'] == 'true':
            generated = self.work / 'generated' / 'endpoints'
            generated.mkdir(parents=True, exist_ok=True)
            (generated / 'projects.ts').write_text('export const listProjects = 1;\n')
            result, _ = self.run_step('publish', **env)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return decided

    def tarball(self, version):
        return self.registry / NAME.replace('/', '__') / (version + '.tgz')

    def manifest(self, version):
        with tarfile.open(self.tarball(version)) as tar:
            return json.load(tar.extractfile('package/package.json'))

    def tags(self):
        return json.loads((self.registry / NAME.replace('/', '__') / 'dist-tags.json').read_text())

    def test_first_contract_is_published_with_its_spec_and_hash(self):
        decided = self.release()
        self.assertEqual(decided['publish'], 'true')
        self.assertEqual(decided['version'], '1.4.1-dev.3')
        manifest = self.manifest('1.4.1-dev.3')
        self.assertEqual(manifest['contractHash'], decided['contract_hash'])
        self.assertEqual(manifest['name'], NAME)
        self.assertIn('orval@8.54.0', manifest['contractGenerator'])
        with tarfile.open(self.tarball('1.4.1-dev.3')) as tar:
            names = tar.getnames()
            # The exported spec, byte for byte (not the canonical form).
            self.assertEqual(tar.extractfile('package/openapi.json').read().decode(), SPEC)
        self.assertIn('package/endpoints/projects.ts', names)
        self.assertNotIn('package/.npmrc', names)
        self.assertEqual(self.tags(), {'dev': '1.4.1-dev.3'})

    def test_unchanged_contract_publishes_nothing_and_keeps_the_dev_tag(self):
        self.release()
        (self.work / 'openapi.json').write_text(SPEC_REFORMATTED)
        decided = self.release(VERSION='1.4.1-dev.4')
        self.assertEqual(decided, {'publish': 'false', 'version': '1.4.1-dev.3',
                                   'contract_hash': self.manifest('1.4.1-dev.3')['contractHash']})
        self.assertFalse(self.tarball('1.4.1-dev.4').exists())
        self.assertEqual(self.tags(), {'dev': '1.4.1-dev.3'})
        self.assertEqual(self.log.read_text().count('publish '), 1)

    def test_changed_contract_publishes_a_new_version(self):
        self.release()
        (self.work / 'openapi.json').write_text(SPEC_CHANGED)
        decided = self.release(VERSION='1.4.1-dev.4')
        self.assertEqual(decided['publish'], 'true')
        self.assertEqual(self.tags(), {'dev': '1.4.1-dev.4'})
        self.assertNotEqual(self.manifest('1.4.1-dev.4')['contractHash'], self.manifest('1.4.1-dev.3')['contractHash'])

    def test_another_orval_version_publishes_a_new_version(self):
        self.release()
        decided = self.release(VERSION='1.4.1-dev.4', ORVAL_VERSION='8.55.0')
        self.assertEqual(decided['publish'], 'true')
        self.assertEqual(self.tags(), {'dev': '1.4.1-dev.4'})

    def test_a_package_published_before_mair_815_is_never_the_same_contract(self):
        legacy = self.registry / NAME.replace('/', '__')
        legacy.mkdir(parents=True)
        with tarfile.open(legacy / '1.4.1-dev.2.tgz', 'w:gz') as tar:
            data = json.dumps({'name': NAME, 'version': '1.4.1-dev.2'}).encode()
            info = tarfile.TarInfo('package/package.json')
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        (legacy / 'dist-tags.json').write_text(json.dumps({'dev': '1.4.1-dev.2'}))
        self.assertEqual(self.release()['publish'], 'true')

    def test_without_skip_unchanged_every_version_is_published(self):
        self.release(SKIP_UNCHANGED='false')
        decided = self.release(VERSION='1.4.1-dev.4', SKIP_UNCHANGED='false')
        self.assertEqual(decided['publish'], 'true')

    def test_rerun_of_a_published_version_is_a_no_op(self):
        self.release()
        decided = self.release()
        self.assertEqual(decided['publish'], 'false')
        self.assertEqual(decided['version'], '1.4.1-dev.3')

    def test_a_version_already_published_with_another_contract_fails(self):
        self.release(SKIP_UNCHANGED='false')
        (self.work / 'openapi.json').write_text(SPEC_CHANGED)
        result, _ = self.run_step('decide', SKIP_UNCHANGED='false')
        self.assertEqual(result.returncode, 1)
        self.assertIn('another contract', result.stdout)

    def test_skip_existing_keeps_the_preview_behaviour(self):
        self.release(VERSION='0.0.0-pr-4-abcdef1', DIST_TAG='pr', SKIP_UNCHANGED='false')
        (self.work / 'openapi.json').write_text(SPEC_CHANGED)
        result, decided = self.run_step('decide', VERSION='0.0.0-pr-4-abcdef1', DIST_TAG='pr',
                                        SKIP_UNCHANGED='false', SKIP_EXISTING='true')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(decided['publish'], 'false')

    def test_registry_errors_fail(self):
        result, values = self.run_step('decide', NPM_BROKEN='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('::error', result.stdout)
        self.assertEqual(values, {})

    def test_missing_spec_fails(self):
        result, _ = self.run_step('decide', SPEC_FILE='missing.json')
        self.assertEqual(result.returncode, 1)
        self.assertIn('not found or empty', result.stdout)


class WiringTest(unittest.TestCase):
    def action(self, name):
        return (ACTIONS / 'release' / name / 'action.yml').read_text()

    def test_both_publish_actions_decide_before_generating(self):
        for name in ('publish-openapi-rust', 'publish-openapi-typescript'):
            text = self.action(name)
            self.assertIn('lib/openapi_package.py\n      run: python3 -I "$SCRIPT" decide', text, name)
            self.assertIn('lib/openapi_package.py\n      run: python3 -I "$SCRIPT" publish', text, name)
            self.assertIn('npx -y "orval@${ORVAL_VERSION}"', text, name)
            self.assertNotIn('npx -y orval ', text + ' ', name)
            self.assertEqual(text.count("if: steps.decide.outputs.publish == 'true'"), 2, name)
            self.assertIn('version:\n    description:', text, name)
            # No more `npm publish` of a shell step: package.json is written by the script.
            self.assertNotIn('npm publish', text, name)

    def test_the_two_actions_pin_the_same_orval(self):
        pins = [line.strip() for name in ('publish-openapi-rust', 'publish-openapi-typescript')
                for line in self.action(name).split('orval_version:')[1].splitlines()[1:4] if 'default:' in line]
        self.assertEqual(len(set(pins)), 1, pins)

    def test_release_dev_skips_unchanged_contracts(self):
        for workflow in ('APIs_cicd.yml', 'BFFs-cicd.yml'):
            text = (WORKFLOWS / workflow).read_text()
            self.assertIn('dist_tag: dev\n', text, workflow)
            block = text[text.index('dist_tag: dev\n'):][:300]
            self.assertIn('skip_unchanged: "true"', block, workflow)

    def test_the_pull_request_preview_is_published_at_every_head(self):
        text = (WORKFLOWS / 'APIs_cicd.yml').read_text()
        block = text[text.index('dist_tag: pr'):][:300]
        self.assertNotIn('skip_unchanged', block)


if __name__ == '__main__':
    unittest.main()
