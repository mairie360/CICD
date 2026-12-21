"""promote_openapi.py against a fake `npm` backed by a folder registry (MAIR-999, MAIR-815).

The promotions used to regenerate the OpenAPI package (`cargo open_api` compiled the whole API in
the promote job); they now republish the package release-dev published for the commit, and only
when the target dist-tag holds another contract.
"""
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ACTION = Path(__file__).parents[1]
SCRIPT = ACTION / 'promote_openapi.py'
WORKFLOWS = Path(__file__).parents[4] / '.github' / 'workflows'

# Shared fake npm (folder registry, dist-tags, every call logged).
FAKE_NPM = (ACTION.parents[1] / 'lib' / 'tests' / 'fake_npm.py').read_text()

NAME = '@mairie360/project-api-openapi'


HASH_A = 'sha256:' + 'a' * 64
HASH_B = 'sha256:' + 'b' * 64


def set_tag(path, tag):
    tags_file = path.parent / 'dist-tags.json'
    tags = json.loads(tags_file.read_text()) if tags_file.exists() else {}
    tags[tag] = path.name[:-4]
    tags_file.write_text(json.dumps(tags))


def make_tarball(path, manifest, files, extra_member=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, 'w:gz') as tar:
        for name, content in {'package.json': json.dumps(manifest), **files}.items():
            data = content.encode()
            info = tarfile.TarInfo('package/' + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        if extra_member:
            tar.addfile(extra_member)


class PromoteOpenapiTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = self.root / 'registry'
        self.registry.mkdir()
        bin_dir = self.root / 'bin'
        bin_dir.mkdir()
        npm = bin_dir / 'npm'
        npm.write_text(FAKE_NPM)
        npm.chmod(0o755)
        self.log = self.root / 'npm.log'
        self.output = self.root / 'output'
        self.env = {
            'PATH': '{}:{}'.format(bin_dir, os.environ['PATH']),
            'NPM_LOG': str(self.log),
            'REGISTRY': str(self.registry),
            'GITHUB_OUTPUT': str(self.output),
            'GITHUB_REPOSITORY_OWNER': 'Mairie360',
            'PACKAGE_NAME': 'project-api',
            'FROM_VERSION': '1.4.1-dev.3',
            'TO_VERSION': '1.4.1-rc.3',
            'DIST_TAG': 'staging',
            'NODE_AUTH_TOKEN': 'token',
        }

    def package(self, version):
        return self.registry / NAME.replace('/', '__') / (version + '.tgz')

    def publish_source(self, **kwargs):
        make_tarball(self.package('1.4.1-dev.3'),
                     {'name': NAME, 'version': '1.4.1-dev.3', 'main': './index.ts'},
                     {'endpoints/projects.ts': 'export const getProjects = 1;\n', 'model/index.ts': 'export {};\n'},
                     **kwargs)

    def run_script(self, **env):
        return subprocess.run([sys.executable, '-I', str(SCRIPT)], env={**self.env, **env},
                              capture_output=True, text=True)

    def outputs(self):
        return dict(line.split('=', 1) for line in self.output.read_text().splitlines())

    def test_republishes_the_dev_package_under_the_staging_version_unchanged(self):
        self.publish_source()
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outputs(), {'published': 'true', 'republished': 'true', 'version': '1.4.1-rc.3'})
        target = self.package('1.4.1-rc.3')
        self.assertTrue(target.exists())
        self.assertEqual(target.with_suffix('.tag').read_text(), 'staging')
        with tarfile.open(target) as tar:
            manifest = json.load(tar.extractfile('package/package.json'))
            endpoint = tar.extractfile('package/endpoints/projects.ts').read().decode()
        self.assertEqual(manifest['version'], '1.4.1-rc.3')
        self.assertEqual(manifest['main'], './index.ts')
        self.assertEqual(endpoint, 'export const getProjects = 1;\n')
        calls = self.log.read_text()
        self.assertIn('publish', calls)
        self.assertIn('--access restricted --tag staging', calls)

    def test_missing_source_reports_false_so_the_caller_regenerates(self):
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outputs(), {'published': 'false', 'republished': 'false', 'version': ''})
        self.assertIn('::warning', result.stdout)
        self.assertNotIn('publish', self.log.read_text())

    def test_rerun_after_publish_is_a_no_op(self):
        self.publish_source()
        make_tarball(self.package('1.4.1-rc.3'), {'name': NAME, 'version': '1.4.1-rc.3'}, {})
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outputs(), {'published': 'true', 'republished': 'false', 'version': '1.4.1-rc.3'})
        self.assertNotIn('pack', self.log.read_text())

    # MAIR-815: the contract did not change since the package `staging` points at.
    def publish(self, version, contract, tag=None, files=None):
        path = self.package(version)
        manifest = {'name': NAME, 'version': version}
        if contract:
            manifest['contractHash'] = contract
        make_tarball(path, manifest, files or {'openapi.json': '{"openapi":"3.1.0"}'})
        if tag:
            set_tag(path, tag)
        return path

    def test_same_contract_as_staging_publishes_nothing(self):
        self.publish('1.4.1-dev.3', HASH_A)
        self.publish('1.4.0-rc.7', HASH_A, tag='staging')
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outputs(), {'published': 'true', 'republished': 'false', 'version': '1.4.0-rc.7'})
        self.assertFalse(self.package('1.4.1-rc.3').exists())
        self.assertNotIn('publish', self.log.read_text())

    def test_changed_contract_is_republished(self):
        self.publish('1.4.1-dev.3', HASH_B)
        self.publish('1.4.0-rc.7', HASH_A, tag='staging')
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outputs(), {'published': 'true', 'republished': 'true', 'version': '1.4.1-rc.3'})
        with tarfile.open(self.package('1.4.1-rc.3')) as tar:
            manifest = json.load(tar.extractfile('package/package.json'))
            self.assertEqual(tar.extractfile('package/openapi.json').read().decode(), '{"openapi":"3.1.0"}')
        self.assertEqual(manifest['contractHash'], HASH_B)
        self.assertEqual(manifest['version'], '1.4.1-rc.3')

    def test_a_package_without_contract_hash_on_the_tag_never_counts_as_the_same(self):
        self.publish('1.4.1-dev.3', HASH_A)
        self.publish('1.4.0-rc.7', None, tag='staging')
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outputs()['republished'], 'true')

    def test_a_commit_that_reused_a_dev_package_promotes_that_contract(self):
        # 1.4.1-dev.3 was never published: its contract equalled 1.4.1-dev.1's, the newest dev
        # package before it. A later dev package (dev.5) is not its contract.
        self.publish('1.4.1-dev.1', HASH_B, files={'openapi.json': '{"openapi":"3.1.0","info":{"title":"one"}}'})
        self.publish('1.4.1-dev.5', HASH_A, tag='dev')
        self.publish('1.4.0-rc.7', HASH_A, tag='staging')
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outputs(), {'published': 'true', 'republished': 'true', 'version': '1.4.1-rc.3'})
        with tarfile.open(self.package('1.4.1-rc.3')) as tar:
            manifest = json.load(tar.extractfile('package/package.json'))
        self.assertEqual(manifest['contractHash'], HASH_B)
        self.assertIn('was not published (contract unchanged)', result.stdout)

    def test_a_reused_package_whose_contract_is_already_on_staging_publishes_nothing(self):
        self.publish('1.4.1-dev.1', HASH_A)
        self.publish('1.4.1-rc.1', HASH_A, tag='staging')
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outputs(), {'published': 'true', 'republished': 'false', 'version': '1.4.1-rc.1'})

    def test_prod_reuses_the_rc_package_of_an_unchanged_staging_promotion(self):
        self.publish('1.4.1-rc.1', HASH_B)
        self.publish('1.4.0', HASH_A, tag='latest')
        result = self.run_script(FROM_VERSION='1.4.1-rc.3', TO_VERSION='1.4.1', DIST_TAG='latest')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outputs(), {'published': 'true', 'republished': 'true', 'version': '1.4.1'})
        self.assertEqual(self.package('1.4.1').with_suffix('.tag').read_text(), 'latest')

    def test_prod_with_the_contract_of_latest_publishes_nothing(self):
        self.publish('1.4.1-rc.3', HASH_A)
        self.publish('1.4.0', HASH_A, tag='latest')
        result = self.run_script(FROM_VERSION='1.4.1-rc.3', TO_VERSION='1.4.1', DIST_TAG='latest')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outputs(), {'published': 'true', 'republished': 'false', 'version': '1.4.0'})
        self.assertFalse(self.package('1.4.1').exists())

    def test_an_older_package_without_contract_hash_is_never_taken_as_the_reused_one(self):
        # Published before MAIR-815: every commit had its own package then, so a missing one is
        # really missing and the caller regenerates it.
        self.publish('1.4.1-dev.1', None)
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.outputs()['published'], 'false')

    def test_a_package_of_the_other_stage_is_never_the_reused_one(self):
        self.publish('1.4.1-rc.1', HASH_A)
        result = self.run_script()
        self.assertEqual(self.outputs()['published'], 'false')

    def test_registry_errors_fail_instead_of_falling_back(self):
        self.publish_source()
        result = self.run_script(NPM_BROKEN='1')
        self.assertEqual(result.returncode, 1)
        self.assertIn('::error', result.stdout)
        self.assertFalse(self.output.exists())

    def test_refuses_a_tarball_escaping_the_extraction_folder(self):
        evil = tarfile.TarInfo('package/../../evil.txt')
        evil.size = 0
        self.publish_source(extra_member=evil)
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn('unexpected path', result.stdout)
        self.assertFalse(self.package('1.4.1-rc.3').exists())

    def test_refuses_a_tarball_of_another_package(self):
        make_tarball(self.package('1.4.1-dev.3'), {'name': '@mairie360/other-openapi', 'version': 'x'}, {})
        result = self.run_script()
        self.assertEqual(result.returncode, 1)
        self.assertIn('expected', result.stdout)


class WorkflowWiringTest(unittest.TestCase):
    """The promotions republish the package and only regenerate it when the source is missing."""

    def check(self, workflow, stack_from):
        text = (WORKFLOWS / workflow).read_text()
        self.assertTrue('uses: ./cicd-repo/actions/release/promote-openapi' in text, workflow)
        for stack, source in stack_from.items():
            self.assertTrue(source in text, '{} {}: source version'.format(workflow, stack))
        self.assertEqual(text.count("steps.promote_openapi.outputs.published != 'true'"), 2, workflow)

    # MAIR-1270: one version from dev to prod, the same for the APIs and the BFFs.
    def test_promote_staging(self):
        self.check('promote-staging.yml', {
            'from dev': 'from_version: ${{ needs.resolve.outputs.dev_version }}',
            'to rc': 'version: ${{ needs.resolve.outputs.rc_version }}',
        })

    def test_promote_prod(self):
        self.check('promote-prod.yml', {
            'from rc': 'from_version: ${{ needs.resolve.outputs.rc_version }}',
        })

    def test_dev_publishes_the_dev_version(self):
        for workflow in ('APIs_cicd.yml', 'BFFs-cicd.yml'):
            text = (WORKFLOWS / workflow).read_text()
            self.assertIn('version: ${{ needs.dev_version.outputs.version }}\n          dist_tag: dev', text, workflow)
            self.assertNotIn('0.0.0-dev', text.replace('(was 0.0.0-dev-<sha7>)', ''), workflow)

    def test_api_pipeline_builds_the_spec_once(self):
        text = (WORKFLOWS / 'APIs_cicd.yml').read_text()
        build = '\n'.join(line for line in (ACTION.parents[1] / 'build' / 'apis' / 'action.yml').read_text().splitlines()
                          if not line.lstrip().startswith('#'))
        self.assertFalse('cargo build' in build, 'the build job compiles the API again')
        self.assertIn('cargo open_api', build)
        # gdpr_contract and release-dev reuse the spec of `build` instead of compiling again.
        self.assertFalse('cargo open_api' in text, 'APIs_cicd.yml still compiles the spec')
        self.assertGreaterEqual(text.count('name: openapi-spec'), 2)

    def test_publish_skips_the_copy_when_the_spec_already_is_openapi_json(self):
        # `cp x x` fails under `set -e`: a spec_file that already is ./openapi.json (same file by
        # identity, so absolute paths count too) must not be copied onto itself.
        action = (ACTION.parent / 'publish-openapi-rust' / 'action.yml').read_text()
        guard = '[ ! "$SPEC_FILE" -ef openapi.json ]'
        copy = 'cp "$SPEC_FILE" openapi.json'
        self.assertIn(guard, action)
        self.assertLess(action.index(guard), action.index(copy))


if __name__ == '__main__':
    unittest.main()
