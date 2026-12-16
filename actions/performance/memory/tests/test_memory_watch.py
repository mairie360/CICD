"""MAIR-1340: the memory of the service under test is measured, capped and judged."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import memory_watch as mw  # noqa: E402

TARGET = "ghcr.io/mairie360/mairie360-api:dev-abc1234"


def state(**containers):
    return {"target": TARGET, "interval": 2, "containers": containers}


class Sizes(unittest.TestCase):
    def test_mair_1340_docker_stats_sizes_are_read_in_mib(self):
        self.assertEqual(mw.used_mib("123.4MiB / 7.6GiB"), 123.4)
        self.assertEqual(mw.used_mib("1.5GiB / 7.6GiB"), 1536)
        self.assertEqual(mw.used_mib("512KiB / 1GiB"), 0.5)
        self.assertAlmostEqual(mw.used_mib("100MB / 1GB"), 95.367, places=2)
        self.assertEqual(mw.used_mib("0B / 0B"), 0)
        self.assertIsNone(mw.used_mib("--"))
        self.assertIsNone(mw.used_mib(""))


class Peaks(unittest.TestCase):
    def test_mair_1340_the_peak_is_kept_and_the_target_flagged(self):
        s = state()
        mw.record(s, "api-1", TARGET, 120.0, TARGET)
        mw.record(s, "api-1", TARGET, 310.26, TARGET)
        mw.record(s, "api-1", TARGET, 200.0, TARGET)
        mw.record(s, "postgres-1", "postgres:18", 90.0, TARGET)
        self.assertEqual(
            s["containers"]["api-1"], {"image": TARGET, "peak_mib": 310.3, "target": True, "measured": True}
        )
        self.assertNotIn("target", s["containers"]["postgres-1"])

    def test_mair_1340_the_docker_hub_prefix_does_not_hide_the_target(self):
        self.assertTrue(mw.is_target("mairie360-api:local", "docker.io/mairie360-api:local"))
        self.assertFalse(mw.is_target(TARGET, ""))
        self.assertFalse(mw.is_target("ghcr.io/mairie360/auth-api:dev", TARGET))

    def test_mair_1340_every_new_container_of_the_target_is_capped_once(self):
        running = {"a1": ("api-1", TARGET), "p1": ("postgres-1", "postgres:18")}
        self.assertEqual(mw.to_cap(running, set(), TARGET), ["a1"])
        self.assertEqual(mw.to_cap(running, {"a1": ("api-1", TARGET)}, TARGET), [])
        # The next module's stack: same name, new container.
        self.assertEqual(mw.to_cap({"a2": ("api-1", TARGET)}, {"a1"}, TARGET), ["a2"])
        self.assertEqual(mw.to_cap(running, set(), ""), [])


def write_cgroup(root, directory, current, inactive_file=None):
    path = os.path.join(root, directory)
    os.makedirs(path)
    with open(os.path.join(path, "memory.current"), "w", encoding="utf-8") as handle:
        handle.write(f"{current}\n")
    if inactive_file is not None:
        with open(os.path.join(path, "memory.stat"), "w", encoding="utf-8") as handle:
            handle.write(f"anon 1\nfile 2\ninactive_file {inactive_file}\nactive_file 3\n")


class Cgroups(unittest.TestCase):
    def test_the_memory_is_read_from_the_cgroup_without_the_inactive_page_cache(self):
        root = tempfile.mkdtemp()
        write_cgroup(root, "system.slice/docker-a1.scope", 100 * mw.MIB, 20 * mw.MIB)
        self.assertEqual(mw.cgroup_usage_mib("a1", root), 80)

    def test_the_cgroupfs_layout_and_a_missing_memory_stat_are_read_too(self):
        root = tempfile.mkdtemp()
        write_cgroup(root, "docker/b2", 50 * mw.MIB)
        self.assertEqual(mw.cgroup_usage_mib("b2", root), 50)

    def test_a_container_without_a_readable_cgroup_reads_none(self):
        self.assertIsNone(mw.cgroup_usage_mib("gone", tempfile.mkdtemp()))


class Poll(unittest.TestCase):
    """The auth-api container of a module whose k6 run lasts a second was missed by a sampler
    that called `docker stats` (one to two seconds a call) every two seconds."""

    def setUp(self):
        self.calls = []
        self.real = mw.docker_run
        self.addCleanup(setattr, mw, "docker_run", self.real)

    def fake(self, ps, stats=""):
        def run(*args):
            self.calls.append(args)
            if args[0] == "ps":
                return 0, ps
            if args[0] == "stats":
                return 0, stats
            return 0, ""
        mw.docker_run = run

    def test_one_poll_measures_a_container_from_its_cgroup_without_docker_stats(self):
        root = tempfile.mkdtemp()
        write_cgroup(root, "system.slice/docker-a1.scope", 30 * mw.MIB, 2 * mw.MIB)
        self.fake(f"a1\tapi-1\t{TARGET}\n")
        st, capped = state(), {}
        mw.poll(st, capped, "384m", TARGET, root)
        self.assertEqual(st["containers"]["api-1"]["peak_mib"], 28)
        self.assertEqual(mw.verdict(st, 384), [])
        self.assertIn("a1", capped)
        self.assertNotIn("stats", [call[0] for call in self.calls])

    def test_docker_stats_reads_the_containers_without_a_cgroup_only(self):
        root = tempfile.mkdtemp()
        write_cgroup(root, "system.slice/docker-a1.scope", 30 * mw.MIB)
        self.fake(f"a1\tapi-1\t{TARGET}\np1\tpostgres-1\tpostgres:18\n", "postgres-1\t90MiB / 7GiB\n")
        st = state()
        mw.poll(st, {}, "384m", TARGET, root)
        self.assertEqual(st["containers"]["postgres-1"]["peak_mib"], 90)
        stats = [call for call in self.calls if call[0] == "stats"]
        self.assertEqual(len(stats), 1)
        self.assertEqual(stats[0][-1], "postgres-1")

    def test_a_target_seen_but_never_measured_fails_as_such(self):
        self.fake(f"a1\tapi-1\t{TARGET}\n")
        st = state()
        mw.poll(st, {}, "384m", TARGET, tempfile.mkdtemp())
        self.assertEqual(mw.verdict(st, 384), ["api-1 was seen but its memory could never be read"])
        self.assertIn("not measured", mw.summary(st, 384))


class Verdict(unittest.TestCase):
    def test_mair_1340_within_budget_passes(self):
        s = state(**{"api-1": {"image": TARGET, "peak_mib": 300.0, "target": True}})
        self.assertEqual(mw.verdict(s, 384), [])

    def test_mair_1340_over_budget_fails(self):
        s = state(**{"api-1": {"image": TARGET, "peak_mib": 400.0, "target": True}})
        self.assertEqual(mw.verdict(s, 384), ["api-1 peaked at 400.0 MiB, over its 384 MiB budget"])

    def test_mair_1340_an_oom_kill_fails_even_under_the_budget(self):
        s = state(**{"api-1": {"image": TARGET, "peak_mib": 380.0, "target": True, "oom_killed": True}})
        self.assertEqual(mw.verdict(s, 384), ["api-1 was OOM-killed under its 384 MiB limit"])

    def test_mair_1340_a_target_never_seen_fails(self):
        s = state(**{"postgres-1": {"image": "postgres:18", "peak_mib": 90.0}})
        self.assertEqual(len(mw.verdict(s, 384)), 1)
        self.assertIn("never seen", mw.verdict(s, 384)[0])

    def test_mair_1340_without_a_target_nothing_is_enforced(self):
        s = {"target": "", "containers": {"front-1": {"image": "front:local", "peak_mib": 900.0}}}
        self.assertEqual(mw.verdict(s, 256), [])


class Summary(unittest.TestCase):
    def test_mair_1340_the_summary_lists_the_target_first_with_its_verdict(self):
        s = state(**{
            "postgres-1": {"image": "postgres:18", "peak_mib": 500.0},
            "api-1": {"image": TARGET, "peak_mib": 400.0, "target": True},
        })
        text = mw.summary(s, 384)
        rows = [line for line in text.splitlines() if line.startswith("| `")]
        self.assertTrue(rows[0].startswith("| `api-1`"))
        self.assertIn("over budget", rows[0])
        self.assertIn("**api-1 peaked at 400.0 MiB, over its 384 MiB budget**", text)


class Report(unittest.TestCase):
    def run_report(self, content, budget="384"):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.json")
            out = os.path.join(tmp, "summary.md")
            if content is not None:
                with open(path, "w", encoding="utf-8") as handle:
                    json.dump(content, handle)
            code = mw.main(["report", "--state", path, "--target", TARGET, "--budget-mib", budget, "--summary", out])
            with open(out, encoding="utf-8") as handle:
                return code, handle.read()

    def test_mair_1340_report_publishes_the_peak_and_sets_the_exit_code(self):
        ok = state(**{"api-1": {"image": TARGET, "peak_mib": 200.0, "target": True}})
        code, text = self.run_report(ok)
        self.assertEqual(code, 0)
        self.assertIn("| `api-1` | `" + TARGET + "` | 200.0 | within budget |", text)
        over = state(**{"api-1": {"image": TARGET, "peak_mib": 500.0, "target": True}})
        self.assertEqual(self.run_report(over)[0], 1)

    def test_mair_1340_a_missing_state_file_fails_when_a_target_is_given(self):
        code, text = self.run_report(None)
        self.assertEqual(code, 1)
        self.assertIn("no container sampled", text)


class Capping(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.real = mw.docker_run
        self.addCleanup(setattr, mw, "docker_run", self.real)

    def fake(self, answers):
        def run(*args):
            self.calls.append(args)
            return answers.get(args[0], (0, ""))
        mw.docker_run = run

    def test_mair_1340_a_failed_docker_update_leaves_the_container_to_cap_again(self):
        self.fake({"update": (1, "")})
        capped = {}
        self.assertFalse(mw.cap(capped, "a1", "api-1", TARGET, "384m"))
        self.assertEqual(capped, {})
        self.assertEqual(mw.to_cap({"a1": ("api-1", TARGET)}, capped, TARGET), ["a1"])

    def test_mair_1340_a_cap_that_never_succeeds_fails_the_verdict(self):
        self.fake({"update": (1, "")})
        st = state(**{"api-1": {"image": TARGET, "peak_mib": 10.0, "target": True}})
        mw.cap({}, "a1" * 8, "api-1", TARGET, "384m", st)
        self.assertEqual(len(mw.verdict(st, 384)), 1)
        self.assertIn("never got its 384 MiB cap", mw.verdict(st, 384)[0])
        # A later successful retry clears it.
        self.fake({"update": (0, "")})
        mw.cap({}, "a1" * 8, "api-1", TARGET, "384m", st)
        self.assertEqual(mw.verdict(st, 384), [])

    def test_mair_1340_a_successful_docker_update_is_recorded_once(self):
        self.fake({"update": (0, "")})
        capped = {}
        self.assertTrue(mw.cap(capped, "a1", "api-1", TARGET, "384m"))
        self.assertEqual(capped, {"a1": ("api-1", TARGET)})
        self.assertEqual(mw.to_cap({"a1": ("api-1", TARGET)}, capped, TARGET), [])

    def test_mair_1340_an_oom_kill_before_the_first_sample_is_reported_as_such(self):
        self.fake({"inspect": (0, "true\n")})
        st = state()
        mw.mark_oom_killed(st, {"a1": ("api-1", TARGET)}, TARGET)
        self.assertTrue(st["containers"]["api-1"]["oom_killed"])
        self.assertEqual(mw.verdict(st, 384), ["api-1 was OOM-killed under its 384 MiB limit"])


class Runner(unittest.TestCase):
    def test_mair_1340_run_sh_keeps_the_exit_code_of_the_load_test(self):
        script = os.path.join(os.path.dirname(HERE), "run.sh")
        env = dict(os.environ, PATH="/nonexistent-docker:" + os.environ["PATH"], GITHUB_STEP_SUMMARY="")
        # No target: nothing is enforced, the command's status is kept (docker may be missing).
        self.assertEqual(subprocess.run([script, "", "256", "true"], env=env, check=False).returncode, 0)
        self.assertEqual(subprocess.run([script, "", "256", "sh", "-c", "exit 3"], env=env, check=False).returncode, 3)
        # A target never seen fails a run whose load test passed.
        self.assertEqual(subprocess.run([script, TARGET, "384", "true"], env=env, check=False).returncode, 1)

    def test_mair_1340_a_crashed_sampler_fails_a_passing_load_test(self):
        here = tempfile.mkdtemp()
        script = os.path.join(here, "run.sh")
        with open(os.path.join(os.path.dirname(HERE), "run.sh"), encoding="utf-8") as handle:
            body = handle.read()
        with open(script, "w", encoding="utf-8") as handle:
            handle.write(body)
        os.chmod(script, 0o755)
        # A sampler that exits 2 on its own, and a report that passes.
        with open(os.path.join(here, "memory_watch.py"), "w", encoding="utf-8") as handle:
            handle.write("import sys\nsys.exit(2 if sys.argv[1] == 'sample' else 0)\n")
        env = dict(os.environ, GITHUB_STEP_SUMMARY="")
        self.assertEqual(subprocess.run([script, "", "256", "sh", "-c", "sleep 1"], env=env, check=False).returncode, 1)
        # The load test's own failure is kept.
        self.assertEqual(subprocess.run([script, "", "256", "sh", "-c", "sleep 1; exit 3"], env=env, check=False).returncode, 3)


if __name__ == "__main__":
    unittest.main()
