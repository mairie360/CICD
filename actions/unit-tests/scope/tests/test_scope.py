"""MAIR-1485: the unit tests a pull request to main runs (scope.py) and the wiring of the actions."""
import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest

import yaml

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[3]
spec = importlib.util.spec_from_file_location('scope', HERE.parent / 'scope.py')
scope = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scope)


def package(name, folder, deps=()):
    manifest = f'/ws/{folder}/Cargo.toml' if folder else '/ws/Cargo.toml'
    return {'name': name, 'id': f'{name} 0.1.0', 'manifest_path': manifest,
            'dependencies': [{'name': d, 'path': f'/ws/crates/{d}'} for d in deps]
            + [{'name': 'serde'}]}


# The shape of Mairie360_API: a root server package and crates, core depending on nothing,
# notification used by most modules.
METADATA = {
    'workspace_root': '/ws',
    'packages': [
        package('server', '', ['calendar', 'core', 'notification']),
        package('calendar', 'crates/calendar', ['notification']),
        package('notification', 'crates/notification', ['realtime']),
        package('realtime', 'crates/realtime'),
        package('core', 'crates/core'),
    ],
}
METADATA['workspace_members'] = [p['id'] for p in METADATA['packages']]

CONFIG = '''
[alias]
cov = ["llvm-cov", "--workspace", "--ignore-filename-regex", "main\\\\.rs|lib\\\\.rs", "--fail-under-lines", "60", "--codecov", "--output-path", "codecov.json"]
'''


class RustScopeTest(unittest.TestCase):
    def decide(self, changed, config=CONFIG):
        return scope.decide_rust(changed, METADATA, config)

    def test_one_crate_runs_it_and_its_dependents_without_threshold(self):
        decision = self.decide(['crates/calendar/src/lib.rs'])
        self.assertEqual(decision.mode, 'partial')
        self.assertEqual(decision.packages, ['calendar', 'server'])
        self.assertEqual(decision.command, [
            'cargo', 'llvm-cov', '--ignore-filename-regex', 'main\\.rs|lib\\.rs', '--codecov',
            '--output-path', 'codecov.json', '-p', 'calendar', '-p', 'server'])

    def test_a_leaf_crate_runs_no_sibling(self):
        self.assertEqual(self.decide(['crates/core/tests/users.rs']).packages, ['core', 'server'])

    def test_root_package_files_only_run_the_root_package(self):
        decision = self.decide(['tests/postman/collection.json', 'src/main.rs'])
        self.assertEqual((decision.mode, decision.packages), ('partial', ['server']))

    def test_transitive_dependents_are_selected(self):
        # realtime is used by notification, itself used by calendar and the server; core does not use it.
        decision = self.decide(['crates/realtime/src/lib.rs'])
        self.assertEqual(decision.packages, ['calendar', 'notification', 'realtime', 'server'])

    def test_every_package_impacted_runs_everything_with_the_threshold(self):
        decision = self.decide(['crates/realtime/src/lib.rs', 'crates/core/src/lib.rs'])
        self.assertEqual(decision.mode, 'full')

    def test_lockfile_and_shared_configuration_run_everything(self):
        for path in ('Cargo.lock', 'Cargo.toml', '.cargo/config.toml', 'rust-toolchain.toml',
                     '.github/workflows/cicd.yml', 'codecov.yml'):
            with self.subTest(path=path):
                decision = self.decide(['crates/core/src/lib.rs', path])
                self.assertEqual(decision.mode, 'full')
                self.assertIn(path, decision.reason)

    def test_a_member_manifest_only_runs_its_package(self):
        self.assertEqual(self.decide(['crates/core/Cargo.toml']).packages, ['core', 'server'])

    def test_no_code_file_runs_no_test(self):
        decision = self.decide(['README.md', 'docs/en/x.md', 'crates/core/docs/y.txt', 'renovate.json'])
        self.assertEqual(decision.mode, 'none')

    def test_file_outside_every_package_runs_everything(self):
        metadata = dict(METADATA, packages=METADATA['packages'][1:],
                        workspace_members=METADATA['workspace_members'][1:])
        decision = scope.decide_rust(['scripts/x.sh'], metadata, CONFIG)
        self.assertEqual(decision.mode, 'full')
        self.assertIn('no workspace package', decision.reason)

    def test_without_alias_builds_the_partial_command(self):
        decision = self.decide(['crates/core/src/lib.rs'], config=None)
        self.assertEqual(decision.command, ['cargo', 'llvm-cov', '--codecov', '--output-path',
                                            'codecov.json', '-p', 'core', '-p', 'server'])

    def test_string_alias_and_equals_thresholds(self):
        config = '[alias]\ncov = "llvm-cov --all-features --workspace --fail-under-lines=80 --codecov --output-path codecov.json"\n'
        decision = self.decide(['crates/core/src/lib.rs'], config=config)
        self.assertEqual(decision.command[:3], ['cargo', 'llvm-cov', '--all-features'])
        self.assertNotIn('--workspace', decision.command)
        self.assertFalse(any(a.startswith('--fail-under') for a in decision.command))

    def test_alias_that_cannot_be_narrowed_runs_everything(self):
        for alias in ('"test --workspace"', '["llvm-cov", "-p", "core"]', '"llvm-cov && echo"'):
            with self.subTest(alias=alias):
                decision = self.decide(['crates/core/src/lib.rs'], config=f'[alias]\ncov = {alias}\n')
                self.assertEqual(decision.mode, 'full')

    def test_single_crate_library_is_full_or_none(self):
        metadata = {'workspace_root': '/ws', 'packages': [package('lib', '')]}
        self.assertEqual(scope.decide_rust(['src/lib.rs'], metadata, None).mode, 'full')
        self.assertEqual(scope.decide_rust(['README.md'], metadata, None).mode, 'none')


class NodeScopeTest(unittest.TestCase):
    PACKAGE = {'scripts': {'test': 'jest --coverage --runInBand'}}

    def decide(self, changed, package=None, existing=lambda path: True):
        return scope.decide_node(changed, self.PACKAGE if package is None else package, existing)

    def test_changed_files_go_to_find_related_tests_without_threshold(self):
        decision = self.decide(['src/routes/user.ts', 'tests/user.test.ts'])
        self.assertEqual(decision.mode, 'partial')
        self.assertEqual(decision.command, [
            'npx', '--no-install', 'jest', '--coverage', '--runInBand', '--ci', '--coverageThreshold',
            '{}', '--passWithNoTests', '--findRelatedTests', '--', 'src/routes/user.ts',
            'tests/user.test.ts'])

    def test_lockfile_and_test_configuration_run_everything(self):
        for path in ('package-lock.json', 'package.json', 'jest.config.ts', 'tsconfig.build.json',
                     '.github/workflows/cicd.yml', '.npmrc'):
            with self.subTest(path=path):
                self.assertEqual(self.decide(['src/a.ts', path]).mode, 'full')

    def test_nested_package_json_is_ordinary_code(self):
        self.assertEqual(self.decide(['tests/fixtures/package.json']).mode, 'partial')

    def test_no_code_file_runs_no_test(self):
        self.assertEqual(self.decide(['README.md', 'docs/fr/x.md']).mode, 'none')

    def test_deleted_files_are_left_out_and_only_deletions_run_everything(self):
        exists = lambda path: path != 'src/gone.ts'  # noqa: E731
        self.assertEqual(self.decide(['src/gone.ts', 'src/a.ts'], existing=exists).command[-1], 'src/a.ts')
        self.assertEqual(self.decide(['src/gone.ts'], existing=exists).mode, 'full')

    def test_test_script_that_is_not_plain_jest_runs_everything(self):
        for script in ('node --test', 'jest && node x.js', 'jest --watch', None):
            with self.subTest(script=script):
                package = {'scripts': {'test': script}} if script else {}
                self.assertEqual(self.decide(['src/a.ts'], package).mode, 'full')


class GitDiffTest(unittest.TestCase):
    def run_git(self, root, *args):
        subprocess.run(['git', '-C', root, *args], check=True, capture_output=True)

    def commit(self, root, path, text):
        file = pathlib.Path(root, path)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)
        self.run_git(root, 'add', '-A')
        self.run_git(root, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', path)

    def test_diff_of_a_merge_commit_is_the_pull_request_only(self):
        with tempfile.TemporaryDirectory() as root:
            self.run_git(root, 'init', '-q', '-b', 'main')
            self.commit(root, 'a.rs', '1')
            event_base = subprocess.run(['git', '-C', root, 'rev-parse', 'HEAD'], check=True,
                                        capture_output=True, text=True).stdout.strip()
            self.run_git(root, 'checkout', '-qb', 'pr')
            self.commit(root, 'crates/core/src/lib.rs', 'x')
            self.run_git(root, 'checkout', '-q', 'main')
            self.commit(root, 'b.rs', 'newer main')  # main moved after the event's base.sha
            self.run_git(root, '-c', 'user.name=t', '-c', 'user.email=t@t', 'merge', '-q',
                         '--no-ff', '-m', 'merge', 'pr')
            self.assertEqual(scope.changed_files(pathlib.Path(root), event_base),
                             ['crates/core/src/lib.rs'])

    def test_detection_failure_runs_everything(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as out:
            output = pathlib.Path(out, 'output')
            scope.main(['rust', '--root', root, '--github-output', str(output)])  # not a git repo
            self.assertIn('mode=full', output.read_text())

    def test_command_file_holds_one_argument_per_nul(self):
        with tempfile.TemporaryDirectory() as out:
            path = pathlib.Path(out, 'cmd')
            scope.write_outputs(scope.Decision('partial', 'r', ['a'], ['cargo', 'a b']), '', str(path))
            self.assertEqual(path.read_bytes(), b'cargo\0a b\0')


class WiringTest(unittest.TestCase):
    ACTIONS = {'apis': 'rust', 'back-lib': 'rust', 'bffs': 'node', 'bffs-lib': 'node'}

    def action(self, name):
        return yaml.safe_load((ROOT / 'actions/unit-tests' / name / 'action.yml').read_text())

    def test_each_action_narrows_pull_requests_to_main_only(self):
        for name, stack in self.ACTIONS.items():
            with self.subTest(action=name):
                steps = self.action(name)['runs']['steps']
                step = next(s for s in steps if s.get('id') == 'scope')
                self.assertIn(f'"$SCOPE" {stack} --base', step['run'])
                self.assertTrue(step['env']['SCOPE'].endswith('/../scope/scope.py'))
                self.assertIn("github.event_name == 'pull_request'", step['env']['PR_TO_MAIN'])
                self.assertIn("github.base_ref == 'main'", step['env']['PR_TO_MAIN'])

    def test_full_run_keeps_the_threshold_command(self):
        commands = {'apis': 'cargo cov', 'back-lib': 'cargo cov', 'bffs': 'npm test', 'bffs-lib': 'npm test'}
        for name, command in commands.items():
            with self.subTest(action=name):
                steps = self.action(name)['runs']['steps']
                run = next(s for s in steps if command in s.get('run', ''))
                self.assertIn("steps.scope.outputs.mode == 'full'", run['if'])

    def test_codecov_upload_skipped_when_no_test_ran(self):
        for name in self.ACTIONS:
            with self.subTest(action=name):
                upload = next(s for s in self.action(name)['runs']['steps']
                              if s.get('uses', '').startswith('codecov/codecov-action'))
                self.assertIn("steps.scope.outputs.mode != 'none'", upload['if'])


if __name__ == '__main__':
    unittest.main()
