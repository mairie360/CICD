"""MAIR-1473: a published dev image is declared to the versions repository, or the job fails."""

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

import yaml

ACTION = pathlib.Path(__file__).resolve().parents[1]
ROOT = ACTION.parents[2]
DIGEST = "sha256:" + "a" * 64
FAKE_GH = """#!/usr/bin/env bash
echo "$*" >> "$CALLS"
cat >> "$CALLS"; echo >> "$CALLS"
case "$(tail -n 1 "$CALLS")" in *"${REFUSE:-none}"*) echo "HTTP 403" >&2; exit 1 ;; esac
"""


class DeclareVersion(unittest.TestCase):
    def run_script(self, images, **env):
        work = pathlib.Path(tempfile.mkdtemp())
        gh = work / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        calls = work / "calls"
        calls.touch()
        full = dict(os.environ, PATH=f"{work}:{os.environ['PATH']}", CALLS=str(calls), IMAGES=images,
                    VERSIONS_REPOSITORY="mairie360/App_versions", ENVIRONMENT="dev", GITHUB_REPOSITORY="mairie360/Database",
                    GITHUB_SHA="b" * 40, GITHUB_RUN_ID="7")
        full.update(env)
        result = subprocess.run([sys.executable, str(ACTION / "declare_version.py")], env=full, capture_output=True, text=True)
        return result, calls.read_text()

    def test_one_dispatch_per_image_with_its_version_and_digest(self):
        result, calls = self.run_script(f"database 4.2.0-dev.31 {DIGEST}\nliquibase-migrations 4.2.0-dev.31 {DIGEST}\n")
        self.assertEqual(result.returncode, 0, result.stdout)
        lines = calls.strip().splitlines()
        self.assertEqual(lines[0], "api -X POST repos/mairie360/App_versions/dispatches --input -")
        bodies = [json.loads(line) for line in lines[1::2]]
        self.assertEqual([b["client_payload"]["service"] for b in bodies], ["database", "liquibase-migrations"])
        self.assertEqual(bodies[0]["event_type"], "service-version")
        self.assertEqual(bodies[0]["client_payload"]["environment"], "dev")
        self.assertEqual(bodies[0]["client_payload"]["digest"], DIGEST)
        self.assertEqual(bodies[0]["client_payload"]["source"]["repository"], "mairie360/Database")

    def test_the_previous_tag_format_is_still_declared(self):
        self.assertEqual(self.run_script(f"compliance-api dev-b84d13b {DIGEST}")[0].returncode, 0)

    def test_a_refused_dispatch_fails_the_job(self):
        result, _ = self.run_script(f"auth-api 1.0.0-dev.1 {DIGEST}", REFUSE="auth-api")
        self.assertEqual(result.returncode, 1)
        self.assertIn("published but", result.stdout)

    def test_a_malformed_image_is_refused_before_any_call(self):
        for images in ("", "auth-api 1.0.0-dev.1", f"auth-api latest {DIGEST}", f"Auth_API 1.0.0 {DIGEST}", "auth-api 1.0.0 sha256:x"):
            result, calls = self.run_script(images)
            self.assertEqual(result.returncode, 2, images)
            self.assertEqual(calls, "", images)


class Wiring(unittest.TestCase):
    def test_every_service_stack_declares_the_image_it_released(self):
        for name in ("APIs_cicd.yml", "BFFs-cicd.yml", "frontend-cicd.yml", "database_cicd.yml"):
            jobs = yaml.safe_load((ROOT / ".github/workflows" / name).read_text())["jobs"]
            job = jobs["declare_dev_version"]
            self.assertEqual(job["needs"], "release-dev", name)
            self.assertIn("github.ref == 'refs/heads/main'", job["if"], name)
            self.assertIn("inputs.versions_repository != ''", job["if"], name)
            self.assertEqual(job["permissions"], {"contents": "read"}, name)
            token = next(s for s in job["steps"] if "create-github-app-token" in s.get("uses", ""))
            self.assertEqual({k: v for k, v in token["with"].items() if k.startswith("permission")}, {"permission-contents": "write"})
            self.assertEqual(token["with"]["repositories"], "${{ steps.target.outputs.name }}", "the token reaches that repository only")
            declare = next(s for s in job["steps"] if "declare-version" in s.get("uses", ""))
            self.assertIn("needs.release-dev.outputs.digest", declare["with"]["images"], name)
            self.assertNotIn("continue-on-error", declare, "a published image that is not declared must be seen")
            self.assertIn("declare_dev_version", jobs["notify-cicd-failure"]["needs"], name)
        images = declare["with"]["images"]
        self.assertIn("liquibase-migrations", images, "the migrations move with the database")


if __name__ == "__main__":
    unittest.main()
