"""MAIR-1485: which workspace packages a pull request can impact."""
import importlib.util
import pathlib
import unittest

SPEC = importlib.util.spec_from_file_location(
    "impacted", pathlib.Path(__file__).resolve().parent.parent / "impacted.py"
)
impacted = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(impacted)

ROOT = "/w"


def package(name, directory, path_deps=()):
    directory = ROOT if directory == "." else f"{ROOT}/{directory}"
    return {
        "name": name,
        "id": f"{name} 0.1.0 (path+file://{directory})",
        "manifest_path": f"{directory}/Cargo.toml",
        "dependencies": [{"name": dep, "path": f"{ROOT}/{path}"} for dep, path in path_deps]
        + [{"name": "serde"}],
    }


def workspace():
    """The Mairie360_API shape: a root server package over module crates."""
    packages = [
        package("mairie360_api", ".", [("core_api", "crates/core"), ("project_api", "crates/project")]),
        package("core_api", "crates/core"),
        package("project_api", "crates/project", [("core_api", "crates/core")]),
        package("calendar_api", "crates/calendar"),
    ]
    return {
        "workspace_root": ROOT,
        "workspace_members": [p["id"] for p in packages],
        "packages": packages,
    }


class DecideTest(unittest.TestCase):
    def decide(self, *changed):
        return impacted.decide(list(changed), workspace())

    def test_leaf_crate_reruns_only_itself(self):
        self.assertEqual(
            self.decide("crates/calendar/src/lib.rs"),
            ("partial", ["calendar_api"]),
        )

    def test_a_crate_reruns_the_packages_depending_on_it(self):
        mode, packages = self.decide("crates/core/src/session.rs")
        self.assertEqual(mode, "partial")
        self.assertEqual(packages, ["core_api", "mairie360_api", "project_api"])

    def test_root_package_code_only_reruns_the_root_package(self):
        self.assertEqual(self.decide("src/main.rs", "tests/health_test.rs"), ("partial", ["mairie360_api"]))

    def test_lockfile_and_workspace_manifest_rerun_everything(self):
        self.assertEqual(self.decide("Cargo.lock")[0], "full")
        self.assertEqual(self.decide("Cargo.toml")[0], "full")
        self.assertEqual(self.decide("crates/core/src/a.rs", "Cargo.lock")[0], "full")

    def test_a_member_manifest_is_that_members_change(self):
        self.assertEqual(self.decide("crates/calendar/Cargo.toml"), ("partial", ["calendar_api"]))

    def test_cargo_config_toolchain_and_workflows_rerun_everything(self):
        for path in (".cargo/config.toml", "rust-toolchain.toml", ".github/workflows/cicd.yml"):
            with self.subTest(path=path):
                self.assertEqual(self.decide(path)[0], "full")

    def test_unknown_file_outside_the_crates_is_not_guessed(self):
        for path in ("init-test.sql", "load-test.js", "Dockerfile", "k6/scenario.js"):
            with self.subTest(path=path):
                self.assertEqual(self.decide(path)[0], "full")

    def test_documentation_only_runs_nothing(self):
        self.assertEqual(self.decide("README.md", "docs/en/api.md", "crates/core/README.md"), ("none", []))

    def test_documentation_next_to_code_keeps_the_code_packages(self):
        self.assertEqual(
            self.decide("README.md", "crates/calendar/src/lib.rs"), ("partial", ["calendar_api"])
        )

    def test_empty_diff_runs_nothing(self):
        self.assertEqual(self.decide(), ("none", []))

    def test_single_package_workspace(self):
        metadata = {
            "workspace_root": ROOT,
            "workspace_members": ["auth 0.1.0"],
            "packages": [{**package("auth_api", "."), "id": "auth 0.1.0"}],
        }
        self.assertEqual(impacted.decide(["src/lib.rs"], metadata), ("partial", ["auth_api"]))


class AliasRegexTest(unittest.TestCase):
    def test_reads_the_regex_of_the_cov_alias(self):
        config = (
            '[alias]\n'
            'cov = ["llvm-cov", "--workspace", "--ignore-filename-regex", "main\\\\.rs|lib\\\\.rs",'
            ' "--fail-under-lines", "60"]\n'
        )
        self.assertEqual(impacted.alias_ignore_regex(config), "main\\.rs|lib\\.rs")

    def test_alias_given_as_one_string(self):
        config = '[alias]\ncov = "llvm-cov --ignore-filename-regex tests/ --codecov"\n'
        self.assertEqual(impacted.alias_ignore_regex(config), "tests/")

    def test_no_regex_or_no_alias_gives_nothing(self):
        self.assertEqual(impacted.alias_ignore_regex('[alias]\ncov = ["llvm-cov"]\n'), "")
        self.assertEqual(impacted.alias_ignore_regex('[env]\nA = "1"\n'), "")


if __name__ == "__main__":
    unittest.main()
