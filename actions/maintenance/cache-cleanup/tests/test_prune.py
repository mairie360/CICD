"""MAIR-1488: which GitHub Actions caches the cleanup deletes."""
import importlib.util
import pathlib
import unittest

import yaml

SPEC = importlib.util.spec_from_file_location(
    "prune", pathlib.Path(__file__).resolve().parent.parent / "prune.py"
)
prune = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prune)

MAIN = "refs/heads/main"
MB = 1048576


def cache(id_, key, ref=MAIN, created="2026-12-18T10:00:00Z", size_mb=100):
    return {"id": id_, "key": key, "ref": ref, "created_at": created, "size_in_bytes": size_mb * MB}


class FamilyTest(unittest.TestCase):
    def test_known_families_lose_their_trailing_hash(self):
        self.assertEqual(prune.family_of("v0-rust-unit_test-Linux-x64-0c0b627b-f92e39e4"), "v0-rust-unit_test")
        self.assertEqual(prune.family_of("node-cache-Linux-x64-npm-abc123"), "node-cache-Linux-x64-npm")
        self.assertEqual(
            prune.family_of("node-modules-Linux-node24-9f8e7d"), "node-modules-Linux-node24"
        )

    def test_other_caches_are_never_touched(self):
        for key in (
            "buildkit-blob-1-sha256:feb051c5df59636296d3055531647dae70995f48bc0d22d6267e4d6997b3ec11",
            "index-buildkit-1-f921bd05#65",
            "gdpr-contract-ai-mairie360/Mairie360_BFF-50306758696-1",
            "rgaa-ai-mairie360/lib-components",
            "Linux-cargo-registry-1234",
        ):
            with self.subTest(key=key):
                self.assertIsNone(prune.family_of(key))


class StaleTest(unittest.TestCase):
    def test_keeps_the_newest_per_family_and_ref(self):
        caches = [
            cache(1, "v0-rust-lint-Linux-x64-aa-11", created="2026-12-16T00:00:00Z"),
            cache(2, "v0-rust-lint-Linux-x64-aa-22", created="2026-12-17T00:00:00Z"),
            cache(3, "v0-rust-lint-Linux-x64-aa-33", created="2026-12-18T00:00:00Z"),
            cache(4, "v0-rust-build-Linux-x64-aa-33", created="2026-12-16T00:00:00Z"),
        ]
        self.assertEqual(sorted(c["id"] for c in prune.stale_caches(caches, set())), [1, 2])

    def test_a_branch_keeps_its_own_newest(self):
        caches = [
            cache(1, "v0-rust-lint-Linux-x64-aa-11", ref=MAIN, created="2026-12-16T00:00:00Z"),
            cache(2, "v0-rust-lint-Linux-x64-aa-22", ref="refs/heads/other", created="2026-12-15T00:00:00Z"),
        ]
        self.assertEqual(prune.stale_caches(caches, set()), [])

    def test_open_pull_requests_keep_their_newest_and_closed_ones_lose_everything(self):
        caches = [
            cache(1, "v0-rust-lint-Linux-x64-aa-11", ref="refs/pull/7/merge", created="2026-12-16T00:00:00Z"),
            cache(2, "v0-rust-lint-Linux-x64-aa-22", ref="refs/pull/7/merge", created="2026-12-17T00:00:00Z"),
            cache(3, "v0-rust-lint-Linux-x64-aa-22", ref="refs/pull/8/merge", created="2026-12-17T00:00:00Z"),
        ]
        stale = prune.stale_caches(caches, {"refs/pull/7/merge"})
        self.assertEqual(sorted(c["id"] for c in stale), [1, 3])

    def test_unknown_families_are_not_listed_even_when_old(self):
        caches = [
            cache(1, "buildkit-blob-1-sha256:aa", created="2026-01-01T00:00:00Z"),
            cache(2, "buildkit-blob-1-sha256:bb", ref="refs/pull/9/merge", created="2026-01-01T00:00:00Z"),
        ]
        self.assertEqual(prune.stale_caches(caches, set()), [])


class PullRequestTest(unittest.TestCase):
    def test_selects_only_the_caches_of_that_pull_request(self):
        caches = [
            cache(1, "v0-rust-lint-Linux-x64-aa-11", ref="refs/pull/7/merge"),
            cache(2, "buildkit-blob-1-sha256:aa", ref="refs/pull/7/merge"),
            cache(3, "v0-rust-lint-Linux-x64-aa-11", ref="refs/pull/70/merge"),
            cache(4, "v0-rust-lint-Linux-x64-aa-11", ref=MAIN),
        ]
        self.assertEqual([c["id"] for c in prune.caches_of_pull_request(caches, 7)], [1, 2])


class RunTest(unittest.TestCase):
    def fake_api(self, caches, pulls, calls):
        def call(path, method="GET"):
            calls.append((method, path))
            if "/actions/caches?" in path:
                return {"actions_caches": caches if "page=1" in path else []}
            if "/pulls?" in path:
                return pulls
            return None
        return call

    def test_prune_deletes_the_stale_ones_only(self):
        caches = [
            cache(1, "v0-rust-lint-Linux-x64-aa-11", created="2026-12-16T00:00:00Z"),
            cache(2, "v0-rust-lint-Linux-x64-aa-22", created="2026-12-18T00:00:00Z"),
            cache(3, "buildkit-blob-1-sha256:aa", created="2026-12-01T00:00:00Z"),
        ]
        calls = []
        prune.run("o/r", self.fake_api(caches, [], calls), prune=True, log=lambda *_: None)
        self.assertEqual([c for c in calls if c[0] == "DELETE"], [("DELETE", "/repos/o/r/actions/caches/1")])

    def test_dry_run_deletes_nothing(self):
        caches = [
            cache(1, "v0-rust-lint-Linux-x64-aa-11", created="2026-12-16T00:00:00Z"),
            cache(2, "v0-rust-lint-Linux-x64-aa-22", created="2026-12-18T00:00:00Z"),
        ]
        calls, lines = [], []
        prune.run("o/r", self.fake_api(caches, [], calls), prune=True, dry_run=True, log=lines.append)
        self.assertEqual([c for c in calls if c[0] == "DELETE"], [])
        self.assertIn("would free 1 cache(s), 100 MB", lines)

    def test_closed_pull_request_mode_never_lists_pulls(self):
        caches = [cache(1, "v0-rust-lint-Linux-x64-aa-11", ref="refs/pull/7/merge")]
        calls = []
        prune.run("o/r", self.fake_api(caches, [], calls), pr=7, log=lambda *_: None)
        self.assertFalse([c for c in calls if "/pulls" in c[1]])
        self.assertEqual([c for c in calls if c[0] == "DELETE"], [("DELETE", "/repos/o/r/actions/caches/1")])

    def test_an_open_pull_request_is_read_from_the_pulls_api(self):
        caches = [
            cache(1, "v0-rust-lint-Linux-x64-aa-11", ref="refs/pull/7/merge", created="2026-12-16T00:00:00Z"),
            cache(2, "v0-rust-lint-Linux-x64-aa-22", ref="refs/pull/7/merge", created="2026-12-18T00:00:00Z"),
        ]
        calls = []
        prune.run("o/r", self.fake_api(caches, [{"number": 7}], calls), prune=True, log=lambda *_: None)
        self.assertEqual([c for c in calls if c[0] == "DELETE"], [("DELETE", "/repos/o/r/actions/caches/1")])


class WorkflowTest(unittest.TestCase):
    """The reusable workflow keeps the narrowest scope and never runs pull request code."""

    ROOT = pathlib.Path(__file__).resolve().parents[4]

    def workflow(self):
        return yaml.safe_load((self.ROOT / ".github" / "workflows" / "cache-cleanup.yml").read_text(encoding="utf-8"))

    def test_only_actions_is_written(self):
        workflow = self.workflow()
        self.assertEqual(workflow[True]["workflow_call"]["inputs"]["cicd_version"]["required"], True)
        self.assertEqual(workflow["permissions"], {"contents": "read"})
        self.assertEqual(workflow["jobs"]["cleanup"]["permissions"], {"contents": "read", "actions": "write"})

    def test_it_never_checks_out_the_pull_request(self):
        steps = self.workflow()["jobs"]["cleanup"]["steps"]
        checkouts = [s for s in steps if str(s.get("uses", "")).startswith("actions/checkout")]
        self.assertEqual(len(checkouts), 1)
        self.assertEqual(checkouts[0]["with"]["repository"], "mairie360/CICD")
        self.assertEqual(checkouts[0]["with"]["persist-credentials"], False)

    def test_a_closed_pull_request_deletes_its_own_caches_only(self):
        steps = {s["name"]: s for s in self.workflow()["jobs"]["cleanup"]["steps"]}
        closed = steps["Delete the caches of the closed pull request"]
        self.assertIn("github.event.action == 'closed'", closed["if"])
        self.assertEqual(closed["with"]["mode"], "pull-request")
        self.assertEqual(steps["Keep the newest cache per job and ref"]["with"]["mode"], "prune")


if __name__ == "__main__":
    unittest.main()
