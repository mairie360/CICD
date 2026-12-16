import contextlib
import io
import json
import os
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import mutation_report as m  # noqa: E402


def cargo_out(root, mutants):
    """mutants: [(name, file, line, summary)] -> <root>/mutants.out/outcomes.json"""
    os.makedirs(os.path.join(root, "mutants.out"))
    outcomes = [{"scenario": "Baseline", "summary": "Success"}]
    for name, file, line, summary in mutants:
        outcomes.append({
            "scenario": {"Mutant": {"name": name, "file": file, "span": {"start": {"line": line, "column": 1}}}},
            "summary": summary,
        })
    with open(os.path.join(root, "mutants.out", "outcomes.json"), "w") as handle:
        json.dump({"outcomes": outcomes}, handle)


class RustTests(unittest.TestCase):
    def test_a_tu_survivor_killed_by_the_ti_pass_is_killed_ti(self):
        with tempfile.TemporaryDirectory() as tu, tempfile.TemporaryDirectory() as ti:
            cargo_out(tu, [
                ("src/a.rs:1: replace f with 1", "src/a.rs", 1, "CaughtMutant"),
                ("src/a.rs:2: replace g with 2", "src/a.rs", 2, "MissedMutant"),
                ("src/a.rs:3: replace h with 3", "src/a.rs", 3, "MissedMutant"),
                ("src/a.rs:4: replace i with 4", "src/a.rs", 4, "Unviable"),
                ("src/a.rs:5: replace j with 5", "src/a.rs", 5, "Timeout"),
            ])
            cargo_out(ti, [("src/a.rs:2: replace g with 2", "src/a.rs", 2, "CaughtMutant"),
                           ("src/a.rs:3: replace h with 3", "src/a.rs", 3, "MissedMutant")])
            statuses = [r["status"] for r in m.rust_records(tu, ti)]
        self.assertEqual(statuses, ["killed_tu", "killed_ti", "survived", "unviable", "timeout"])

    def test_without_a_ti_pass_the_tu_survivors_stay_survivors(self):
        with tempfile.TemporaryDirectory() as tu:
            cargo_out(tu, [("src/a.rs:2: replace g with 2", "src/a.rs", 2, "MissedMutant")])
            self.assertEqual(m.rust_records(tu, None)[0]["status"], "survived")

    def test_the_ti_config_names_only_the_survivors_and_escapes_for_the_regex_crate(self):
        with tempfile.TemporaryDirectory() as tu:
            cargo_out(tu, [
                ("src/a.rs:1: replace f -> bool with true", "src/a.rs", 1, "CaughtMutant"),
                ("src/a.rs:2: replace <impl A>::g -> Vec<(u8, u8)> with vec![]", "src/a.rs", 2, "MissedMutant"),
            ])
            text, count = m.rust_ti_config(tu)
        self.assertEqual(count, 1)
        self.assertNotIn("replace f", text)
        pattern = json.loads(text.split("[", 1)[1].rsplit("]", 1)[0].strip().rstrip(","))
        self.assertEqual(pattern, "^src/a\\.rs:2: replace <impl A>::g -> Vec<\\(u8, u8\\)> with vec!\\[\\]$")

    def test_the_ti_config_keeps_the_settings_of_the_repository_config(self):
        with tempfile.TemporaryDirectory() as tu:
            cargo_out(tu, [("src/a.rs:2: replace g with 2", "src/a.rs", 2, "MissedMutant")])
            base = os.path.join(tu, "mutants.toml")
            with open(base, "w") as handle:
                handle.write('features = ["it"]\nexamine_re = ["old"]\nexclude_globs = ["src/gen/**"]\n')
            text, _ = m.rust_ti_config(tu, base)
        config = tomllib.loads(text)
        self.assertEqual(config["features"], ["it"])
        self.assertEqual(config["exclude_globs"], ["src/gen/**"])
        self.assertEqual(config["examine_re"], ["^src/a\\.rs:2: replace g with 2$"])

    def test_quoted_arguments_lose_their_quotes(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            m.main(["split-args", "--file 'src/jwt_manager/**'"])
        self.assertEqual(out.getvalue().splitlines(), ["--file", "src/jwt_manager/**"])

    def test_two_mutants_of_one_line_stay_distinct_through_merge(self):
        mutants = [{"mutatorName": "ConditionalExpression", "replacement": "true", "status": status,
                    "location": {"start": {"line": 3, "column": column}, "end": {"line": 3, "column": column + 1}}}
                   for column, status in ((4, "Killed"), (20, "Survived"))]
        with tempfile.TemporaryDirectory() as root:
            report, records = os.path.join(root, "report.json"), os.path.join(root, "records.json")
            with open(report, "w") as handle:
                json.dump({"files": {"src/a.ts": {"mutants": mutants}}}, handle)
            m.write(records, m.node_records([report], "tu", ""))
            statuses = sorted(r["status"] for r in m.merge([records]))
        self.assertEqual(statuses, ["killed_tu", "survived"])

    def test_the_baseline_gets_the_features_and_packages_of_the_mutation_passes(self):
        with tempfile.TemporaryDirectory() as root:
            base = os.path.join(root, "mutants.toml")
            with open(base, "w") as handle:
                handle.write('features = ["it"]\nadditional_cargo_args = ["--locked"]\n')
            args = m.cargo_args("--file 'src/**' --features=extra -p api --jobs 2", base)
        self.assertEqual(args, ["--features", "it", "--locked", "--features=extra", "-p", "api"])
        self.assertEqual(m.cargo_args("--file src/a.rs", "/nonexistent"), [])

    def test_a_missing_output_directory_is_empty(self):
        self.assertEqual(m.rust_records("/nonexistent", None), [])


def stryker(path, mutants, tests=None):
    report = {"files": {"src/x.ts": {"mutants": mutants}}, "testFiles": {}}
    for file, ids in (tests or {}).items():
        report["testFiles"][file] = {"tests": [{"id": i, "name": i} for i in ids]}
    with open(path, "w") as handle:
        json.dump(report, handle)


def mutant(status, line=1, killed_by=None, name="ConditionalExpression"):
    return {"id": str(line), "mutatorName": name, "status": status, "replacement": "true",
            "location": {"start": {"line": line, "column": 1}}, "killedBy": killed_by or []}


class NodeTests(unittest.TestCase):
    def test_auto_layer_tells_unit_from_integration_by_the_killing_test_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.json")
            stryker(path, [
                mutant("Killed", 1, ["a"]),
                mutant("Killed", 2, ["b"]),
                mutant("Killed", 3, ["a", "b"]),
                mutant("Survived", 4),
                mutant("NoCoverage", 5),
                mutant("CompileError", 6),
                mutant("Timeout", 7),
            ], {"tests/unit.test.ts": ["a"], "tests/x.upstream-mocks.test.ts": ["b"]})
            statuses = [r["status"] for r in m.node_records([path], "auto", "upstream|integration")]
        self.assertEqual(statuses, ["killed_tu", "killed_ti", "killed_tu", "survived", "no_coverage", "unviable", "timeout"])

    def test_a_suite_with_a_fixed_layer_labels_its_kills(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "r.json")
            stryker(path, [mutant("Killed", 1, ["z"])])
            self.assertEqual(m.node_records([path], "ti", "")[0]["status"], "killed_ti")

    def test_the_best_verdict_over_several_suites_wins(self):
        with tempfile.TemporaryDirectory() as d:
            one, two = os.path.join(d, "1.json"), os.path.join(d, "2.json")
            stryker(one, [mutant("Survived", 1)])
            stryker(two, [mutant("Killed", 1, ["z"])])
            records = m.node_records([one, two], "tu", "")
        self.assertEqual([r["status"] for r in records], ["killed_tu"])


class MergeTests(unittest.TestCase):
    def test_the_best_verdict_per_mutant_wins_across_record_files(self):
        with tempfile.TemporaryDirectory() as d:
            paths = []
            for index, status in enumerate(("survived", "killed_ti", "unviable")):
                path = os.path.join(d, "%d.json" % index)
                json.dump([{"file": "a", "line": 1, "name": "n", "status": status}], open(path, "w"))
                paths.append(path)
            self.assertEqual([r["status"] for r in m.merge(paths)], ["killed_ti"])


class SummaryTests(unittest.TestCase):
    RECORDS = [
        {"file": "a", "line": 1, "name": "n1", "status": "killed_tu"},
        {"file": "a", "line": 2, "name": "n2", "status": "killed_ti"},
        {"file": "a", "line": 3, "name": "n3", "status": "survived"},
        {"file": "b", "line": 1, "name": "n4", "status": "no_coverage"},
        {"file": "b", "line": 2, "name": "n5", "status": "unviable"},
        {"file": "b", "line": 3, "name": "n6", "status": "timeout"},
    ]

    def test_the_score_counts_timeouts_and_ignores_unviable_mutants(self):
        data = m.summary(self.RECORDS, "r", "abc", "rust", "2026-12-17", "")
        totals = data["totals"]
        self.assertEqual((totals["tested"], totals["unviable"]), (5, 1))
        self.assertEqual(totals["score"], 60.0)  # 3 detected of 5
        self.assertEqual(data["files"]["a"]["score"], 66.67)
        self.assertEqual([s["mutation"] for s in data["survivors"]], ["n3", "n4"])
        self.assertTrue(data["survivors"][1]["no_coverage"])

    def test_an_empty_run_has_no_score_and_still_renders(self):
        data = m.summary([], "r", "abc", "node", "2026-12-17", "")
        self.assertIsNone(data["totals"]["score"])
        self.assertIn("n/a", m.markdown(data))

    def test_the_markdown_lists_the_weakest_files_first(self):
        text = m.markdown(m.summary(self.RECORDS, "r", "abc1234", "rust", "d", ""))
        self.assertLess(text.index("`b`"), text.index("`a`"))


if __name__ == "__main__":
    unittest.main()
