"""MAIR-1485: which jest tests a pull request can impact."""
import importlib.util
import pathlib
import unittest

SPEC = importlib.util.spec_from_file_location(
    "impacted", pathlib.Path(__file__).resolve().parent.parent / "impacted.py"
)
impacted = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(impacted)


class DecideTest(unittest.TestCase):
    def test_sources_and_tests_are_related_files(self):
        self.assertEqual(
            impacted.decide(["src/routes/users.ts", "tests/users.test.ts", "src/routes/users.ts"]),
            ("partial", ["src/routes/users.ts", "tests/users.test.ts"]),
        )

    def test_dependencies_and_config_rerun_everything(self):
        for path in ("package.json", "package-lock.json", "jest.config.ts", "tsconfig.json",
                     "contracts/openapi.json", "Dockerfile", ".github/workflows/cicd.yml",
                     "scripts/gen.ts", "src"):
            with self.subTest(path=path):
                self.assertEqual(impacted.decide([path])[0], "full")

    def test_one_global_change_wins_over_related_files(self):
        self.assertEqual(impacted.decide(["src/a.ts", "package-lock.json"])[0], "full")

    def test_documentation_and_newman_collection_run_nothing(self):
        self.assertEqual(
            impacted.decide(["README.md", "docs/fr/bff.md", "tests/postman/collection.json"]),
            ("none", []),
        )

    def test_newman_collection_next_to_source_keeps_the_source(self):
        self.assertEqual(
            impacted.decide(["tests/postman/collection.json", "src/a.ts"]), ("partial", ["src/a.ts"])
        )

    def test_empty_diff_runs_nothing(self):
        self.assertEqual(impacted.decide([]), ("none", []))


if __name__ == "__main__":
    unittest.main()
