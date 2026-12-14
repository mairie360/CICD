import json
import pathlib
import re
import subprocess
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import list_crates  # noqa: E402

ROOT = HERE.parents[3]


def fake_metadata(root, packages, members=None, returncode=0):
    """A `subprocess.run` stand-in answering `cargo metadata --no-deps` for a workspace at `root`."""
    pkgs = [{'id': '{} 0.1.0'.format(name), 'name': name, 'manifest_path': '{}/{}'.format(root, path)}
            for name, path in packages]
    ids = [p['id'] for p in pkgs if members is None or p['name'] in members]
    out = json.dumps({'packages': pkgs, 'workspace_members': ids, 'workspace_root': root})

    def run(cmd, **kwargs):
        assert cmd[:2] == ['cargo', 'metadata'] and '--no-deps' in cmd, cmd
        return subprocess.CompletedProcess(cmd, returncode, stdout=out)
    return run


WORKSPACE = fake_metadata('/w', [
    ('mairie360_api', 'Cargo.toml'),
    ('core_api', 'crates/core/Cargo.toml'),
    ('calendar_api', 'crates/calendar/Cargo.toml'),
])


class ListCratesTest(unittest.TestCase):
    """MAIR-1413: one unit-test job per workspace crate, one single job for a single-crate repo."""

    def test_a_single_crate_repo_keeps_one_job_running_cargo_cov_unchanged(self):
        run = fake_metadata('/w', [('auth_api', 'Cargo.toml')])
        self.assertEqual(list_crates.crates('.', run), (['all'], 'all'))
        self.assertEqual(list_crates.cov_args('.', 'all', run), [])

    def test_a_workspace_gives_one_job_per_member_and_the_root_package_saves_the_cache(self):
        self.assertEqual(list_crates.crates('.', WORKSPACE),
                         (['calendar_api', 'core_api', 'mairie360_api'], 'mairie360_api'))

    def test_a_virtual_workspace_lets_the_first_member_save_the_cache(self):
        run = fake_metadata('/w', [('b_api', 'crates/b/Cargo.toml'), ('a_api', 'crates/a/Cargo.toml')])
        self.assertEqual(list_crates.crates('.', run), (['a_api', 'b_api'], 'a_api'))

    def test_a_crate_job_excludes_every_other_member_from_the_test_run_and_the_report(self):
        self.assertEqual(list_crates.cov_args('.', 'core_api', WORKSPACE),
                         ['--exclude', 'calendar_api', '--exclude', 'mairie360_api'])

    def test_a_workspace_member_named_all_is_refused(self):
        run = fake_metadata('/w', [('all', 'Cargo.toml'), ('other', 'crates/other/Cargo.toml')])
        with self.assertRaises(SystemExit):
            list_crates.crates('.', run)

    def test_an_unknown_crate_fails_the_job(self):
        with self.assertRaises(SystemExit):
            list_crates.cov_args('.', 'nope', WORKSPACE)

    def test_a_failing_cargo_metadata_fails_the_listing(self):
        with self.assertRaises(SystemExit):
            list_crates.crates('.', fake_metadata('/w', [('a', 'Cargo.toml')], returncode=101))


def read(path):
    return (ROOT / path).read_text(encoding='utf-8')


def job(workflow, name):
    """Text of the job `name` of `workflow` (two-space job keys, as in every workflow here)."""
    match = re.search(r'^  {}:\n(.*?)(?=^  [a-z_-]+:\n|\Z)'.format(re.escape(name)), workflow, re.S | re.M)
    assert match, name
    return match.group(1)


class WiringTest(unittest.TestCase):
    """The matrix and cache wiring of APIs_cicd.yml and the apis actions (MAIR-1413)."""

    def setUp(self):
        self.workflow = read('.github/workflows/APIs_cicd.yml')

    def test_the_crate_jobs_are_a_matrix_over_the_listing_named_after_their_crate(self):
        crate = job(self.workflow, 'unit_test_crate')
        self.assertIn('fromJSON(needs.unit_test_crates.outputs.crates)', crate)
        self.assertIn('fail-fast: false', crate)
        self.assertIn('name: Unit tests (${{ matrix.crate }})', crate)

    def test_the_required_unit_tests_check_keeps_its_name_and_fails_with_any_crate(self):
        gate = job(self.workflow, 'unit_test')
        self.assertIn('name: Unit tests\n', gate)
        self.assertIn('unit_test_crate', gate)
        self.assertIn('!cancelled()', gate)
        self.assertIn("!= 'success'", gate)

    def test_only_the_saver_crate_writes_the_coverage_cache_and_only_on_main(self):
        crate = job(self.workflow, 'unit_test_crate')
        self.assertIn("github.ref == 'refs/heads/main' && matrix.crate == needs.unit_test_crates.outputs.saver", crate)

    def test_one_coverage_key_for_every_crate_job_and_plain_keys_kept_apart(self):
        unit = read('actions/unit-tests/apis/action.yml')
        lint = read('actions/lint/apis/action.yml')
        build = read('actions/build/apis/action.yml')
        self.assertIn('shared-key: unit_test', unit)
        self.assertIn("save-if: ${{ inputs.save_cache == 'true' }}", unit)
        self.assertIn('shared-key: lint', lint)
        self.assertIn("save-if: ${{ github.ref == 'refs/heads/main' }}", lint)
        # Measured: clippy's artifacts do not serve `cargo run` (22s -> 6m08s), build keeps its own.
        self.assertIn('shared-key: build', build)
        self.assertIn("save-if: ${{ github.ref == 'refs/heads/main' }}", build)

    def test_the_dependencies_job_restores_no_cache_and_compiles_no_tool(self):
        deps = read('actions/dependencies/apis/action.yml')
        self.assertNotIn('rust-cache', deps)
        self.assertNotIn('cargo install', deps)
        self.assertIn('tool: cargo-audit', deps)

    def test_each_crate_uploads_its_coverage_under_its_own_codecov_flag(self):
        unit = read('actions/unit-tests/apis/action.yml')
        self.assertIn('flags: ${{ steps.crate.outputs.flag }}', unit)
        self.assertIn('name: ${{ steps.crate.outputs.flag }}', unit)


if __name__ == '__main__':
    unittest.main()
