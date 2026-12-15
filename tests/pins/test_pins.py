"""Pins of this repository's own workflows."""

import pathlib
import re
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


class UniqueKeyLoader(yaml.SafeLoader):
    """Refuses a duplicated key, which the default loader silently overwrites."""

    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(key, deep=deep) for key, _ in node.value]
        duplicated = {key for key in keys if keys.count(key) > 1}
        if duplicated:
            raise yaml.constructor.ConstructorError(None, None, f"duplicated keys {duplicated}", node.start_mark)
        return super().construct_mapping(node, deep=deep)


def uses_references(text):
    """Every `uses:` reference of a workflow or composite action, with the comment that follows it."""
    return re.findall(r"^\s*-?\s*uses:\s*(\S+)[ \t]*(#[^\n]*)?$", text, flags=re.MULTILINE)


def unpinned_third_party(text):
    """Third-party references that are not a commit SHA followed by a `# <ref>` comment on the same line.

    The comment is the tag Renovate keeps up to date (`# v7`), or the branch or tool it follows
    (`# stable`, `# cargo-llvm-cov`); on another line Renovate does not read it.

    Local actions (`./`) and our own `mairie360/` references are not third-party: the latter stay on
    their release tags and move with `cicd_version`.
    """
    problems = []
    for reference, comment in uses_references(text):
        if reference.startswith("./") or reference.startswith("mairie360/") or reference.startswith("docker://"):
            continue
        if not re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", reference) or not re.fullmatch(r"#\s*[\w.+-]+", comment or ""):
            problems.append(reference)
    return problems


def version(tag):
    return tuple(int(part) for part in tag.lstrip("v").split("."))


class GdprCallerTest(unittest.TestCase):
    """MAIR-686: Renovate's pull requests on this repository must pass the GDPR checklist."""

    def setUp(self):
        self.text = (WORKFLOWS / "gdpr-pr.yml").read_text(encoding="utf-8")

    def test_mair_686_gdpr_caller_runs_a_release_that_skips_bot_pull_requests(self):
        # v4.12.0 blocked every Renovate pull request: the bot exemption came with v4.12.1.
        uses = re.findall(r"uses: mairie360/CICD/\.github/workflows/gdpr-pr-cicd\.yml@(v\d+\.\d+\.\d+)", self.text)
        inputs = re.findall(r"cicd_version: (v\d+\.\d+\.\d+)", self.text)
        self.assertEqual(len(uses), 1)
        self.assertEqual(inputs, uses)
        self.assertGreaterEqual(version(uses[0]), (4, 12, 1))

    def test_mair_686_gdpr_caller_passes_only_the_ai_review_secrets(self):
        job = yaml.load(self.text, Loader=UniqueKeyLoader)["jobs"]["gdpr"]
        self.assertEqual(job["secrets"], {
            "ANTHROPIC_REVIEW_API_KEY": "${{ secrets.ANTHROPIC_REVIEW_API_KEY }}",
            "ANTHROPIC_WORKSPACE_ID": "${{ secrets.ANTHROPIC_WORKSPACE_ID }}",
        })

    def test_mair_686_a_duplicated_key_is_refused(self):
        with self.assertRaises(yaml.constructor.ConstructorError):
            yaml.load("a: 1\na: 2\n", Loader=UniqueKeyLoader)

class ThirdPartyActionsPinnedTest(unittest.TestCase):
    """MAIR-686: a moved tag must not change what runs with the CI secrets."""

    def test_mair_686_every_third_party_action_is_pinned_by_sha_with_its_tag_in_a_comment(self):
        files = sorted(list(WORKFLOWS.glob("*.y*ml")) + list((ROOT / "actions").rglob("action.y*ml")) + list((ROOT / ".github" / "actions").rglob("action.y*ml")))
        self.assertGreater(len(files), 50)
        references = 0
        problems = {}
        for path in files:
            text = path.read_text(encoding="utf-8")
            references += len(uses_references(text))
            found = unpinned_third_party(text)
            if found:
                problems[str(path.relative_to(ROOT))] = found
        self.assertGreater(references, 100)
        self.assertEqual(problems, {})

    def test_mair_686_a_moving_tag_a_missing_comment_and_an_abbreviated_sha_are_refused(self):
        sha = "3d3c42e" + "0" * 33
        self.assertEqual(unpinned_third_party(f"      - uses: actions/checkout@{sha} # v7\n"), [])
        self.assertEqual(unpinned_third_party("      - uses: actions/checkout@v7\n"), ["actions/checkout@v7"])
        self.assertEqual(unpinned_third_party("      - uses: actions/checkout@main # v7\n"), ["actions/checkout@main"])
        self.assertEqual(unpinned_third_party(f"      - uses: actions/checkout@{sha}\n"), [f"actions/checkout@{sha}"])
        self.assertEqual(unpinned_third_party(f"      # v7\n      - uses: actions/checkout@{sha}\n"), [f"actions/checkout@{sha}"])
        self.assertEqual(unpinned_third_party(f"      - uses: actions/checkout@{sha[:7]} # v7\n"), [f"actions/checkout@{sha[:7]}"])
        self.assertEqual(unpinned_third_party(f"      - uses: actions/cache/save@{sha} # v5.0.1\n"), [])

    def test_mair_686_local_and_own_references_are_not_third_party(self):
        text = "uses: ./actions/promote/resolve\nuses: mairie360/CICD/.github/workflows/x.yml@v5.14.2\nuses: docker://alpine:3\n"
        self.assertEqual(unpinned_third_party(text), [])


if __name__ == "__main__":
    unittest.main()


STACK_WORKFLOWS = sorted(
    path for path in WORKFLOWS.glob("*.yml")
    if path.name.endswith("cicd.yml") and "workflow_call" in path.read_text(encoding="utf-8")
)


MAIN_GATE = re.compile(r"""^(github\.ref\s*==\s*['"]refs/heads/main['"]|['"]refs/heads/main['"]\s*==\s*github\.ref)$""")


def top_level_parts(expression, operator):
    """The operands of `operator` outside any parentheses or quotes."""
    parts, depth, quote, start, i = [], 0, None, 0, 0
    while i < len(expression):
        char = expression[i]
        if quote:
            quote = None if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif depth == 0 and expression.startswith(operator, i):
            parts.append(expression[start:i])
            start = i + len(operator)
            i = start
            continue
        i += 1
    parts.append(expression[start:])
    return [part.strip() for part in parts]


def encloses(expression):
    """Whether the first parenthesis closes on the last character."""
    depth = 0
    for i, char in enumerate(expression):
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth == 0:
            return i == len(expression) - 1
    return False


def requires_main(condition):
    """Whether a job condition can only be true on main: `github.ref == 'refs/heads/main'` is one
    of its top-level `&&` operands and no top-level `||` offers another way in."""
    expression = str(condition or "").strip()
    if expression.startswith("${{") and expression.endswith("}}"):
        expression = expression[3:-2].strip()
    while expression.startswith("(") and expression.endswith(")") and encloses(expression):
        expression = expression[1:-1].strip()
    if len(top_level_parts(expression, "||")) > 1:
        return False
    return any(MAIN_GATE.match(part) for part in top_level_parts(expression, "&&"))


# MAIR-1244 x MAIR-1304: the only jobs given a write scope off main, with the exact scopes they get.
# Each one must be limited to the pull requests of the repository itself (never a fork) opened by
# a person (never a bot): the contract previews are published before the merge on purpose.
PULL_REQUEST_WRITE_EXCEPTIONS = {
    ("APIs_cicd.yml", "contract_preview"): {"packages"},
}
SAME_REPO_GATE = "github.event.pull_request.head.repo.full_name == github.repository"
HUMAN_GATE = "github.event.pull_request.user.type != 'Bot'"


def only_own_pull_requests(condition):
    """Whether a condition limits a job to same-repository pull requests opened by a person."""
    expression = " ".join(str(condition or "").split())
    if expression.startswith("${{") and expression.endswith("}}"):
        expression = expression[3:-2].strip()
    parts = top_level_parts(expression, "&&")
    return (
        len(top_level_parts(expression, "||")) == 1
        and "github.event_name == 'pull_request'" in parts
        and SAME_REPO_GATE in parts
        and HUMAN_GATE in parts
    )


class RequiresMainTest(unittest.TestCase):
    """MAIR-1304: the gate check reads the condition, not a substring of it."""

    def test_mair_1304_an_equality_gate_requires_main(self):
        self.assertTrue(requires_main("github.ref == 'refs/heads/main'"))
        self.assertTrue(requires_main("${{ github.ref == 'refs/heads/main' }}"))
        self.assertTrue(requires_main("always() && github.ref == 'refs/heads/main' && !inputs.dry_run"))
        self.assertTrue(requires_main("github.ref == 'refs/heads/main' && (needs.a.result == 'success' || needs.a.result == 'skipped')"))

    def test_mair_1304_a_negated_or_bypassed_gate_does_not(self):
        self.assertFalse(requires_main("github.ref != 'refs/heads/main'"))
        self.assertFalse(requires_main("!(github.ref == 'refs/heads/main')"))
        self.assertFalse(requires_main("github.ref == 'refs/heads/main' || github.event_name == 'pull_request'"))
        self.assertFalse(requires_main("contains(github.ref, 'refs/heads/main')"))
        self.assertFalse(requires_main("(github.ref == 'refs/heads/main') || (inputs.force)"))
        self.assertFalse(requires_main(""))
        self.assertTrue(requires_main("(github.ref == 'refs/heads/main')"))


class ReusableWorkflowPermissionsTest(unittest.TestCase):
    """MAIR-1304: a job of a stack workflow never inherits the caller's write scopes."""

    def load(self, path):
        return yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeyLoader)

    def test_mair_1304_stack_workflows_default_to_a_read_only_token(self):
        self.assertTrue(STACK_WORKFLOWS)
        for path in STACK_WORKFLOWS:
            with self.subTest(workflow=path.name):
                permissions = self.load(path).get("permissions")
                self.assertIsInstance(permissions, dict, "no top-level permissions: jobs inherit the caller's write scopes")
                self.assertNotIn("write", permissions.values())

    def test_mair_1304_write_scopes_only_on_jobs_that_run_on_main(self):
        for path in STACK_WORKFLOWS:
            for name, job in self.load(path)["jobs"].items():
                writes = [scope for scope, level in (job.get("permissions") or {}).items() if level == "write"]
                if not writes:
                    continue
                with self.subTest(workflow=path.name, job=name):
                    allowed = PULL_REQUEST_WRITE_EXCEPTIONS.get((path.name, name))
                    if allowed is not None:
                        self.assertEqual(set(writes), allowed, "a pull request job gets exactly its listed write scopes")
                        self.assertTrue(only_own_pull_requests(job.get("if")), "a pull request job with a write scope runs on own, human pull requests only")
                        continue
                    self.assertTrue(requires_main(job.get("if")), f"{writes} granted to a job that also runs off main")

    def test_mair_1304_every_pull_request_write_exception_still_exists(self):
        jobs = {(path.name, name) for path in STACK_WORKFLOWS for name in self.load(path)["jobs"]}
        self.assertLessEqual(set(PULL_REQUEST_WRITE_EXCEPTIONS), jobs, "remove the exceptions whose job is gone")

    def test_mair_1304_a_pull_request_exception_needs_both_gates(self):
        both = f"github.event_name == 'pull_request' && {SAME_REPO_GATE} && {HUMAN_GATE}"
        self.assertTrue(only_own_pull_requests(both))
        self.assertFalse(only_own_pull_requests(f"github.event_name == 'pull_request' && {SAME_REPO_GATE}"))
        self.assertFalse(only_own_pull_requests(f"{both} || github.event_name == 'push'"))
