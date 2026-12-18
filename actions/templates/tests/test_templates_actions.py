"""MAIR-1273 / MAIR-1274: the actions of the document templates repository.

- bundle.sh builds the archive mairie360-api reads: reproducible, manifest written, only
  templates/, fonts/ and assets/, no hidden file;
- check.sh runs document-check of the API image and fails the job when the API would refuse
  the bundle (and, for the self-test, when a broken bundle is accepted);
- publish.sh uploads exactly the checked archive and reads back the version it wrote;
- plan.sh resumes the dev publication of a release a stopped run left unpublished.

docker and aws are faked: the tests run without a daemon nor a bucket.
"""

import hashlib
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
BUNDLE = HERE / "bundle" / "bundle.sh"
CHECK = HERE / "check" / "check.sh"
PUBLISH = HERE / "publish" / "publish.sh"
PLAN = HERE / "publish" / "plan.sh"
ATTACH = HERE / "publish" / "attach.sh"


def write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else content.encode())


def checkout(root: Path) -> None:
    write(root / "templates/attestation/template.typ", "= Attestation")
    write(root / "templates/attestation/schema.json", "{}")
    write(root / "templates/attestation/example.json", "{}")
    write(root / "fonts/Font.ttf", b"\x00\x01")
    write(root / "assets/logo.png", b"\x89PNG")
    write(root / "README.md", "not in the bundle")
    write(root / "templates/.draft/template.typ", "hidden")
    write(root / ".github/workflows/ci.yml", "hidden")


def run(args, env=None, **kwargs):
    return subprocess.run(
        [str(a) for a in args], capture_output=True, text=True, env={**os.environ, **(env or {})}, **kwargs
    )


class Bundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        checkout(self.tmp / "src")

    def build(self, out="out", version="1.2.0", commit="abc123"):
        result = run([BUNDLE, self.tmp / "src", self.tmp / out, version, commit])
        self.assertEqual(result.returncode, 0, result.stderr)
        return (self.tmp / out / "bundle.tar.gz").read_bytes()

    def test_the_bundle_holds_the_manifest_and_the_three_folders_only(self):
        data = self.build()
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            names = sorted(tar.getnames())
            manifest = json.load(tar.extractfile("manifest.json"))
            self.assertTrue(all(m.isfile() for m in tar.getmembers()))
            self.assertTrue(all(m.uid == 0 and m.mtime == 0 for m in tar.getmembers()))
        self.assertEqual(names, [
            "assets/logo.png",
            "fonts/Font.ttf",
            "manifest.json",
            "templates/attestation/example.json",
            "templates/attestation/schema.json",
            "templates/attestation/template.typ",
        ])
        self.assertEqual(manifest, {"format": 1, "version": "1.2.0", "commit": "abc123"})

    def test_the_bundle_is_reproducible_and_its_sha256_written(self):
        first = self.build("a")
        os.utime(self.tmp / "src/templates/attestation/template.typ", (1, 1))
        second = self.build("b")
        self.assertEqual(first, second)
        sha = (self.tmp / "a/bundle.tar.gz.sha256").read_text().split()[0]
        self.assertEqual(sha, hashlib.sha256(first).hexdigest())

    def test_without_commit_the_manifest_says_null(self):
        data = self.build(commit="")
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            self.assertIsNone(json.load(tar.extractfile("manifest.json"))["commit"])

    def test_a_version_that_could_break_the_manifest_is_refused(self):
        for version in ['1.0"', "1 0", ""]:
            result = run([BUNDLE, self.tmp / "src", self.tmp / "x", version])
            self.assertNotEqual(result.returncode, 0, version)
        result = run([BUNDLE, self.tmp / "src", self.tmp / "x", "1.0.0", "not-a-sha"])
        self.assertNotEqual(result.returncode, 0)

    def test_a_checkout_without_templates_is_refused(self):
        (self.tmp / "empty").mkdir()
        result = run([BUNDLE, self.tmp / "empty", self.tmp / "x", "1.0.0"])
        self.assertNotEqual(result.returncode, 0)


FAKE_DOCKER = """#!/usr/bin/env bash
# docker run ... <image> document-check /work/bundle.tar.gz --out /work/previews: prints a report, writes a
# preview into the mounted folder and exits FAKE_CODE.
printf '%s\\n' "$*" >> "$FAKE_LOG"
work=""
for a in "$@"; do case "$a" in *:/work) work="${a%:/work}" ;; esac; done
echo "bundle 1.2.0 (commit -), Typst 0.15.1"
echo "ok       attestation"
[ -n "$work" ] && touch "$work/previews/attestation.example.pdf"
exit "${FAKE_CODE:-0}"
"""


class Sabotage(unittest.TestCase):
    """The self-test breaks every template, and never the checkout itself."""

    SABOTAGE = HERE / "selftest" / "sabotage.sh"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        checkout(self.tmp / "src")
        write(self.tmp / "src/templates/other/template.typ", "= Other")

    def test_compile_breaks_every_template(self):
        result = run([self.SABOTAGE, self.tmp / "src", self.tmp / "out", "compile"])
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in ["attestation", "other"]:
            self.assertIn("#let broken = (", (self.tmp / f"out/templates/{name}/template.typ").read_text())
        self.assertEqual((self.tmp / "src/templates/attestation/template.typ").read_text(), "= Attestation")

    def test_example_replaces_every_example_with_an_array(self):
        run([self.SABOTAGE, self.tmp / "src", self.tmp / "out", "example"])
        data = json.loads((self.tmp / "out/templates/attestation/example.json").read_text())
        self.assertIsInstance(data, list)
        self.assertTrue((self.tmp / "out/fonts/Font.ttf").exists())

    def test_nothing_to_break_is_an_error(self):
        (self.tmp / "empty/templates").mkdir(parents=True)
        self.assertNotEqual(run([self.SABOTAGE, self.tmp / "empty", self.tmp / "out", "compile"]).returncode, 0)
        self.assertNotEqual(run([self.SABOTAGE, self.tmp / "src", self.tmp / "out", "other"]).returncode, 0)


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        bin_dir = self.tmp / "bin"
        write(bin_dir / "docker", FAKE_DOCKER)
        (bin_dir / "docker").chmod(0o755)
        write(self.tmp / "bundle.tar.gz", b"archive")
        self.env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "FAKE_LOG": str(self.tmp / "docker.log"),
            "GITHUB_STEP_SUMMARY": str(self.tmp / "summary.md"),
        }

    def check(self, code, expect="pass"):
        return run(
            [CHECK, self.tmp / "bundle.tar.gz", "ghcr.io/mairie360/mairie360-api:dev", self.tmp / "previews", expect],
            env={**self.env, "FAKE_CODE": str(code)},
        )

    def test_a_clean_bundle_passes_and_keeps_its_previews_and_report(self):
        result = self.check(0)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.tmp / "previews/attestation.example.pdf").exists())
        self.assertIn("ok       attestation", (self.tmp / "previews/report.txt").read_text())
        self.assertIn("mairie360-api:dev", (self.tmp / "summary.md").read_text())
        log = (self.tmp / "docker.log").read_text()
        self.assertIn("--entrypoint /app/mairie360-api", log)
        self.assertIn("document-check /work/bundle.tar.gz", log)
        self.assertIn("--network none", log)

    def test_a_bundle_the_api_refuses_fails_the_job(self):
        result = self.check(1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("refused by the API", result.stdout + result.stderr)

    def test_an_unreadable_bundle_fails_even_the_self_test(self):
        self.assertNotEqual(self.check(2).returncode, 0)
        self.assertNotEqual(self.check(2, "fail").returncode, 0)

    def test_an_image_without_document_check_never_passes_the_self_test(self):
        # The server of an older image starts and dies (Rust panic, exit 101): not a refusal.
        for code in (101, 125, 127):
            self.assertNotEqual(self.check(code, "fail").returncode, 0, code)
            self.assertNotEqual(self.check(code).returncode, 0, code)

    def test_the_self_test_fails_when_a_broken_bundle_is_accepted(self):
        self.assertEqual(self.check(1, "fail").returncode, 0)
        result = self.check(0, "fail")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("should have been refused", result.stdout + result.stderr)


FAKE_AWS = """#!/usr/bin/env bash
# aws --endpoint-url E s3api put-object|get-object ...: a bucket in $FAKE_BUCKET.
printf '%s\\n' "$*" >> "$FAKE_LOG"
op="$4"; shift 4
key=""; body=""; out=""; vid=""
while [ $# -gt 0 ]; do
  case "$1" in
    --key) key="$2"; shift 2 ;;
    --body) body="$2"; shift 2 ;;
    --version-id) vid="$2"; shift 2 ;;
    --bucket|--content-type|--metadata|--query|--output) shift 2 ;;
    *) out="$1"; shift ;;
  esac
done
mkdir -p "$FAKE_BUCKET/$(dirname "$key")"
case "$op" in
  put-object)
    v="${FAKE_VERSION-v-$(date +%N)}"
    cp "$body" "$FAKE_BUCKET/$key"; [ -z "$v" ] || cp "$body" "$FAKE_BUCKET/$key.$v"
    # Another run writes the key right after this upload.
    [ -z "${FAKE_RACE:-}" ] || echo "another archive" > "$FAKE_BUCKET/$key"
    echo "$v" ;;
  get-object)
    src="$FAKE_BUCKET/$key"; [ -z "$vid" ] || src="$FAKE_BUCKET/$key.$vid"
    if [ -n "${FAKE_CORRUPT:-}" ]; then echo corrupt > "$out"; else cp "$src" "$out"; fi; echo '{}' ;;
esac
"""


class Publish(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        bin_dir = self.tmp / "bin"
        write(bin_dir / "aws", FAKE_AWS)
        (bin_dir / "aws").chmod(0o755)
        write(self.tmp / "bundle.tar.gz", b"the checked archive")
        self.sha = hashlib.sha256(b"the checked archive").hexdigest()
        self.env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "FAKE_LOG": str(self.tmp / "aws.log"),
            "FAKE_BUCKET": str(self.tmp / "bucket"),
            "AWS_ACCESS_KEY_ID": "SCWPUBLISH",
            "AWS_SECRET_ACCESS_KEY": "publish-secret",
            "GITHUB_OUTPUT": str(self.tmp / "output"),
        }

    def publish(self, sha=None, **env):
        return run(
            [PUBLISH, self.tmp / "bundle.tar.gz", sha or self.sha, "mairie360-templates-dev"],
            env={**self.env, **env},
        )

    def test_the_checked_archive_lands_at_the_object_the_api_reads(self):
        result = self.publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.tmp / "bucket/templates/bundle.tar.gz").read_bytes(), b"the checked archive"
        )
        self.assertIn("version_id=v-", (self.tmp / "output").read_text())
        log = (self.tmp / "aws.log").read_text()
        self.assertIn("--endpoint-url https://s3.fr-par.scw.cloud", log)
        self.assertNotIn("publish-secret", result.stdout + result.stderr)

    def test_another_archive_than_the_checked_one_is_refused(self):
        result = self.publish(sha="0" * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not the archive the CI checked", result.stdout + result.stderr)
        self.assertFalse((self.tmp / "aws.log").exists(), "nothing uploaded")

    def test_a_read_back_that_differs_fails_the_job(self):
        result = self.publish(FAKE_CORRUPT="1")
        self.assertNotEqual(result.returncode, 0)

    def test_the_version_this_run_uploaded_is_read_back(self):
        result = self.publish(FAKE_RACE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--version-id v-", (self.tmp / "aws.log").read_text())

    def test_an_unversioned_bucket_is_refused(self):
        for version in ("", "None"):
            result = self.publish(FAKE_VERSION=version)
            self.assertNotEqual(result.returncode, 0, version)
            self.assertIn("gave no version id", result.stdout + result.stderr)

    def test_the_publication_key_is_required(self):
        result = self.publish(AWS_ACCESS_KEY_ID="")
        self.assertNotEqual(result.returncode, 0)


FAKE_GH = """#!/usr/bin/env bash
# gh release view TAG --json assets --jq ...: the asset names in $FAKE_ASSETS (one per line).
[ -z "${FAKE_GH_FAIL:-}" ] || { echo "HTTP 502" >&2; exit 1; }
printf '%s' "${FAKE_ASSETS:-}"
"""


FAKE_GH_ATTACH = """#!/usr/bin/env bash
# gh release view ...: the asset names of $FAKE_ASSETS; gh release upload TAG FILE...: logged.
printf '%s\\n' "$*" >> "$FAKE_LOG"
case "$2" in
  view) printf '%b' "${FAKE_ASSETS:-}" ;;
  upload) [ -z "${FAKE_UPLOAD_FAIL:-}" ] || { echo "HTTP 502" >&2; exit 1; } ;;
esac
"""


class Attach(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        write(self.tmp / "bin/gh", FAKE_GH_ATTACH)
        (self.tmp / "bin/gh").chmod(0o755)
        write(self.tmp / "bundle/bundle.tar.gz", b"archive")
        write(self.tmp / "bundle/bundle.tar.gz.sha256", b"sum")
        self.log = self.tmp / "gh.log"
        self.env = {"PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "FAKE_LOG": str(self.log)}

    def attach(self, assets, **env):
        result = run([ATTACH, "1.2.0", self.tmp / "bundle"], env={**self.env, "FAKE_ASSETS": assets, **env})
        uploads = [line for line in (self.log.read_text() if self.log.exists() else "").splitlines()
                   if line.startswith("release upload")]
        return result, uploads

    def test_a_new_release_gets_both_files(self):
        result, uploads = self.attach("")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(uploads), 2)
        self.assertTrue(all("--clobber" not in u for u in uploads))

    def test_an_archive_without_its_checksum_gets_the_checksum_alone(self):
        result, uploads = self.attach("bundle.tar.gz\\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(uploads), 1)
        self.assertIn("bundle.tar.gz.sha256", uploads[0])
        self.assertNotIn("bundle/bundle.tar.gz ", uploads[0] + " ")
        self.assertIn("bundle.tar.gz is already attached", result.stdout)

    def test_a_complete_release_is_left_untouched(self):
        result, uploads = self.attach("bundle.tar.gz\\nbundle.tar.gz.sha256\\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(uploads, [])

    def test_a_failed_upload_stops_the_job(self):
        result, _ = self.attach("", FAKE_UPLOAD_FAIL="1")
        self.assertNotEqual(result.returncode, 0)


class Plan(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        bin_dir = self.tmp / "bin"
        write(bin_dir / "gh", FAKE_GH)
        (bin_dir / "gh").chmod(0o755)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
        for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "one"]):
            run(["git", *args], env=git, cwd=self.repo)
        self.env = {"PATH": f"{bin_dir}:{os.environ['PATH']}"}

    def tag(self, name):
        run(["git", "tag", name], cwd=self.repo)

    def plan(self, **env):
        output = self.tmp / "output"
        output.write_text("")
        result = run([PLAN], env={**self.env, "GITHUB_OUTPUT": str(output), **env}, cwd=self.repo)
        values = dict(line.split("=", 1) for line in output.read_text().splitlines())
        return result, values

    def test_a_new_release_is_published(self):
        result, values = self.plan(NEW_RELEASE="true", NEW_VERSION="1.3.0")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(values, {"publish": "true", "resume": "false", "version": "1.3.0", "has_asset": "false"})

    def test_nothing_without_a_release_at_this_commit(self):
        result, values = self.plan(NEW_RELEASE="false")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(values["publish"], "false")

    def test_a_release_already_published_to_dev_is_left_alone(self):
        self.tag("v1.2.0")
        _, values = self.plan(NEW_RELEASE="false", FAKE_ASSETS="bundle.tar.gz\npublished-dev.txt\n")
        self.assertEqual(values["publish"], "false")

    def test_an_unfinished_release_is_resumed_with_its_archive(self):
        self.tag("v1.1.0")
        self.tag("v1.2.0")
        result, values = self.plan(NEW_RELEASE="false", FAKE_ASSETS="bundle.tar.gz\nbundle.tar.gz.sha256\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(values, {"publish": "true", "resume": "true", "version": "1.2.0", "has_asset": "true"})

    def test_a_release_stopped_before_its_asset_is_resumed_from_scratch(self):
        self.tag("v1.2.0")
        _, values = self.plan(NEW_RELEASE="false", FAKE_ASSETS="")
        self.assertEqual((values["resume"], values["has_asset"]), ("true", "false"))

    def test_an_unreadable_release_stops_the_job(self):
        self.tag("v1.2.0")
        result, _ = self.plan(NEW_RELEASE="false", FAKE_GH_FAIL="1")
        self.assertNotEqual(result.returncode, 0)


class Wiring(unittest.TestCase):
    """The workflows of the templates repository use these actions as documented."""

    ROOT = HERE.parent.parent

    def text(self, path):
        return (self.ROOT / path).read_text()

    def test_publication_only_after_the_check_of_the_same_archive(self):
        workflow = self.text(".github/workflows/templates-cicd.yml")
        self.assertIn("actions/templates/bundle", workflow)
        self.assertIn("actions/templates/check", workflow)
        self.assertIn("actions/templates/publish", workflow)
        self.assertIn("refs/heads/main", workflow)
        self.assertIn("actions/templates/selftest", workflow, "the CI self-test runs on every event")
        self.assertIn("kind: [compile, example]", workflow)
        self.assertIn("expect: fail", self.text("actions/templates/selftest/action.yml"))
        release = workflow.split("  release-dev:")[1].split("  notify-cicd-failure:")[0]
        self.assertIn("needs: [security_sast, check, selftest]", release)
        self.assertLess(
            release.index("uses: ./cicd-repo/actions/templates/check"),
            release.index("uses: ./cicd-repo/actions/templates/publish\n"),
        )

    def test_a_rerun_resumes_the_release_it_left_unpublished(self):
        release = self.text(".github/workflows/templates-cicd.yml").split("  release-dev:")[1]
        self.assertIn("actions/templates/publish/plan.sh", release)
        self.assertIn("if: steps.plan.outputs.resume != 'true' && steps.plan.outputs.publish == 'true'", release)
        self.assertIn("already holds another bundle", release)
        attach = release.split("- name: Attach the bundle to the release")[1].split("- name:")[0]
        self.assertIn("if: steps.plan.outputs.publish == 'true'\n", attach,
                      "a resumed release gets its missing checksum back")
        self.assertIn("actions/templates/publish/attach.sh", attach)
        self.assertLess(release.index("already holds another bundle"),
                        release.index("- name: Attach the bundle to the release"))
        self.assertNotIn("steps.release.outputs.new_release_published == 'true'", release)

    def test_the_promoted_version_is_checked_as_a_whole(self):
        workflow = self.text(".github/workflows/templates-promote.yml")
        pattern = workflow.split('"$VERSION" =~ ', 1)[1].split(" ]]", 1)[0]
        for value, ok in (("1.2.3", True), ("10.0.12", True), ("1.2.3-extra", False),
                          ("1.2.3.4", False), ("1.2.3\nevil", False), ("01.2.3", False), ("", False)):
            result = subprocess.run(["bash", "-c", f'[[ "$1" =~ {pattern} ]]', "_", value])
            self.assertEqual(result.returncode == 0, ok, value)

    def test_promotion_republishes_the_release_asset_without_rebuilding(self):
        workflow = self.text(".github/workflows/templates-promote.yml")
        self.assertNotIn("actions/templates/bundle", workflow, "a promotion never rebuilds")
        self.assertIn("gh release download", workflow)
        self.assertIn("actions/templates/check", workflow)
        self.assertIn("actions/templates/publish", workflow)
        self.assertIn("environment: ${{ inputs.environment == 'prod' && 'Prod' || 'Staging' }}", workflow)


if __name__ == "__main__":
    unittest.main()
