# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

Centralized CI/CD for the **mairie360** GitHub org (project "Mairie360"). It contains **no application code** — only:

- **Reusable workflows** in `.github/workflows/*_cicd.yml` (`on: workflow_call`), consumed by the org's application repos.
- **Composite actions** in `actions/<type>/<stack>/action.yml` (MAIR-493, see "Composite actions" below), invoked by those reusable workflows.
- **Shared test files** in `tests/` (`zap/zap_hooks.py`, `k6/coverage.js`): the OpenAPI coverage
  gate mounted by the consumers' ZAP / k6 compose stacks (see "OpenAPI coverage gate" below),
  and `gdpr/`, the GDPR checks: the inventory gate of the database and the log marker test of
  the APIs and BFFs (see "GDPR inventory gate" and "GDPR log marker" below), and `a11y/`,
  the RGAA engine (see "RGAA engine" below).
- This repo's own release pipeline (`.github/workflows/cicd.yml` + `.releaserc.json`), plus Renovate automation.

Apart from `tests/gdpr` and `tests/a11y` (`npm ci && npm test` there, also the `gdpr` and `a11y` jobs of `lint.yml`), there is nothing to build, run, or unit-test locally. Changes are validated by the downstream repos that call these workflows. `.github/workflows/lint.yml` runs [`actionlint`](https://github.com/rhysd/actionlint) on every PR and, as a reusable workflow, as the `lint` job that `cicd.yml`'s `release` depends on (SC2086/SC2016/SC2129 shellcheck findings are ignored until the existing ones are cleaned up) and checks that each `actions/**/action.yml` has a `runs:` block; run the same locally with `docker run --rm -v "$PWD":/repo -w /repo rhysd/actionlint:1.7.12`. The ZAP and k6 files under `tests/` can be exercised by hand: `python3` with a fake `zap` object for the hook, `docker run grafana/k6` for the module.

Dependency automation is delegated: `renovate.json` only does `"extends": ["github>mairie360/renovate-config"]`, so the actual Renovate rules live in the org's `mairie360/renovate-config` repo, not here.

## How consumers use this repo

A downstream repo references a reusable workflow and passes `cicd_version` (a ref of this repo — tag or SHA):

```yaml
jobs:
  ci:
    uses: mairie360/CICD/.github/workflows/APIs_cicd.yml@vX.Y.Z
    with:
      cicd_version: vX.Y.Z   # same release as the `uses:` ref
      package_name: my-api
    secrets:
      CODECOV_TOKEN: ${{ secrets.CODECOV_TOKEN }}
      N8N_WEBHOOK_SECRET: ${{ secrets.N8N_WEBHOOK_SECRET }}
      ANTHROPIC_REVIEW_API_KEY: ${{ secrets.ANTHROPIC_REVIEW_API_KEY }}
```

Callers list their secrets, never `secrets: inherit`. Where each secret lives (org, `Prod` /
`Release` environment) is the "Secrets" table of `README.md`: the release app key and the
journal's Claude key are environment secrets restricted to `main`, read only by the jobs that name
that environment; the AI reviews (pull requests included) get the low-quota
`ANTHROPIC_REVIEW_API_KEY`.

**Composite actions are not called directly across repos.** Each reusable workflow re-checks-out `mairie360/CICD` at `${{ inputs.cicd_version }}` into `cicd-repo/`, then uses `./cicd-repo/actions/<type>/<stack>` (or `./cicd-repo/actions/<group>/<name>` for the release, shared security and notify actions). This is why `cicd_version` is a required input on almost every workflow. When you change a composite action's inputs/outputs, every reusable workflow that consumes it (and every downstream caller) must be updated in lockstep.

Every stack workflow, `front-libs-cicd.yml` included, now takes `cicd_version` and checks out `cicd-repo/` (at least for `security/semgrep` and `notify/cicd-failure`). Since MAIR-493 every check job checks it out too, to run its `actions/<type>/<stack>` action: the jobs that did not need this repo before only check out `actions/` (`sparse-checkout: actions`) so that the consumer's own tools (`eslint .`, jest, cargo, a `COPY . .` build context) never see this repo's files; the jobs that already checked it out (`security_sast`, ZAP / k6, release and notify jobs) keep the full checkout, since the ZAP / k6 stacks mount `cicd-repo/tests/`.

## Release / promotion model (shared by all stack workflows)

Since v4.4.0 (MAIR-494) a push to `main` stops at `release-dev`; staging and prod are manual runs of
two reusable workflows, called by a `promote-staging.yml` / `promote-prod.yml` of each service repo
(`workflow_dispatch` on main, `sha` input). Shape of `APIs_cicd`, `BFFs-cicd`, `frontend-cicd`,
`database_cicd`, then of the promotions:

```
dependencies → (lint, security_audit, security_sast) → build ∥ test   (unit tests only need lint, run in parallel with build)
  → dev_version (X.Y.Z-dev.N, semantic-release dry run) → release-dev (no environment)
                      build once + SBOM/provenance/revision label → X.Y.Z-dev.N → Trivy → cosign sign → dev

promote-staging.yml   resolve (X.Y.Z-dev.N of the commit exists, main run green) → integration (APIs, BFFs) ∥ ZAP then k6 (one job) ∥ e2e (fronts, MAIR-1400) on <image>@<dev digest>
                      → promote (environment: Staging) verify + RE-TAG digest of X.Y.Z-dev.N → X.Y.Z-rc.N / staging
promote-prod.yml      resolve (X.Y.Z-rc.N of the commit exists) → version (semantic-release dry run on the commit)
                      → gates, all on the promoted commit / <image>@<staging digest>:
                          database: release_folder ∥ gdpr_inventory
                          apis, bffs: gdpr_marker ∥ gdpr_simulation
                          fronts: gdpr_simulation ∥ rgaa ∥ e2e_tests
                      → promote (environment: Prod) tag + GitHub release on the commit → RE-TAG digest of X.Y.Z-rc.N → X.Y.Z / latest
                        → prune the -dev.* / -rc.* tags of the released history (continue-on-error)
```

Which checks run where:

| When | Database | APIs / BFFs | Fronts |
| --- | --- | --- | --- |
| every event (stack workflow) | Semgrep GDPR rules | Semgrep GDPR rules, `gdpr_contract` (OpenAPI) | Semgrep GDPR rules |
| promote-staging | — | integration (APIs, BFFs), ZAP, k6 | ZAP, k6, `e2e_tests` (MAIR-1400) |
| promote-prod | `release_folder`, `gdpr_inventory` | `gdpr_marker`, `gdpr_simulation` | `gdpr_simulation`, `rgaa`, `e2e_tests` (only when a version is released, or in a dry run) |

A failed prod gate skips `promote` (each one is in its `needs` with `success || skipped`, `skipped`
being a gate of another stack) and is notified. The GDPR gates of a stack without their file
(`gdpr/inventory.yaml`, `gdpr-marker.yaml`, `gdpr-simulation.yaml`) are skipped with a warning.
`actions/promote/gdpr-gates/tests` (in `lint.yml`) keeps this wiring, and keeps the promotion gates
out of every other workflow. Each prod gate's detection is tested in `tests/gdpr` (`marker/marker.test.mjs`:
a leaking service; `inventory.test.mjs`: an inventory gap; `simulation/simulation.test.mjs`); the
OpenAPI check of the stack workflows has its own tests (`contract/contract.test.mjs`: a credentials
field in a contract).

Key invariants:

- **Images are built exactly once** (in `release-dev`). Staging and prod "releases" only add tags to an existing digest (`docker buildx imagetools create`, via the shared `docker-release` action, on all four stack workflows) — never rebuild. Preserve this; rebuilding per-environment is a regression.
- **One semver version from dev to prod** (MAIR-1270, epic MAIR-1269): `X.Y.Z-dev.N` → `X.Y.Z-rc.N` → `X.Y.Z`, the same for the images and the OpenAPI packages (dist-tags `dev` / `staging` / `latest`); an OpenAPI package is only published when its contract changes (MAIR-815): it keeps the version of the first commit that carried that contract, so a package version can lag behind the image; no git tag for the prereleases. `X.Y.Z` is semantic-release's version for the commit from the last `v*` tag (next patch when nothing calls for a release, `1.0.0` without a tag), `N` the first-parent commits since that tag (`actions/lib/prerelease.py`). Both are computed once, by the `dev_version` job of each stack workflow (`next-version`, `contents: write` for semantic-release, kept out of `release-dev`), and carried by the tags afterwards: `-rc.N` keeps the X.Y.Z and N of `-dev.N` even if a release moved the last tag since. The images carry the commit in their `org.opencontainers.image.revision` label: `resolve` finds the prerelease tag of a commit by its possible N (`candidate_counts`, one per release tag it contains) and that label (`actions/lib/ghcr.py`, registry API, standard library). The gates of `main-gates` / promote-staging run on `<image>@<digest>`. After a prod release, `actions/release/prune-prerelease-tags` removes the `-dev.*` / `-rc.*` tags of the released version and of lower versions whose image is the released commit or an ancestor (later commits stay promotable), by moving each tag onto an empty placeholder manifest and deleting its package version (GHCR has no tag DELETE); digests and npm prereleases are never deleted. Libraries are unchanged. `frontend-dev-exception.yml` / `frontend-isolated-qa.yml` (retired per-module fronts) still use `dev-<sha>`.
- **Promotion is by digest of the promoted commit** (MAIR-416, MAIR-494): staging resolves `X.Y.Z-dev.N`, prod resolves `X.Y.Z-rc.N` of the commit `actions/promote/resolve` picked (`source_sha` of `docker-release`, which is not the run's `GITHUB_SHA`: a promotion runs on main's tip), each checked against the digest `resolve` read (`expected_digest`) and against its cosign signature (`--certificate-github-workflow-sha` = that commit). Never promote from a mobile tag (`dev`, `staging`, `latest`): an approval can wait for hours while another commit moves it.
- `release-dev` is gated on `if: github.ref == 'refs/heads/main'`; the promotions' `resolve` job on the default branch, and every other promotion job needs it.
- **Prod tags a commit that is usually behind main's tip** (Renovate keeps merging): `actions/promote/next-version` runs semantic-release in dry-run against a local bare mirror where `main` is that commit (`url.<mirror>.insteadOf` on `<repo url>` and `<repo url>.git`: semantic-release reads `origin`, which has no `.git`, and cycjimmy's `repository_url` input never reaches it; `actions/promote/next-version/tests` runs that step), then `actions/promote/create-release` pushes the `v<version>` tag with a token of the release app Acme-Global-Bot (`contents` + `workflows` write) and creates the GitHub release on it (`--verify-tag`) with GITHUB_TOKEN. Notes over GitHub's 125 000-character body limit are cut at a line boundary by `fit_notes.py`, with a link to the tag's commits; the `## Accessibilité (RGAA)` section is kept whole. GitHub refuses a new ref from an app without `workflows` when the commit's workflows differ from main's (always the case once Renovate bumped the CICD pin), and GITHUB_TOKEN can never have that permission. The app must keep `Workflows: write`, and since its tag push starts workflows, a service's `on.push` must filter `branches`. `release/semantic-tag` (which tags main's tip) is no longer used by the service stacks, only by the libraries.
- **One job per type of test** (MAIR-1406 and MAIR-1413 reverted: a job per module or per crate held too many runners at once): `unit_test` of `APIs_cicd.yml` runs one `cargo cov` for the whole workspace, and `integration_tests` and `security_performance_tests` (ZAP then k6 on the same runner, MAIR-1491: two jobs held two of the organisation's 20 runners per run, and a whole-platform promotion dozens) of promote-staging and main-gates are one job each; a failed ZAP step does not skip k6 (`!cancelled()`: one run, both reports) and the job fails when either fails; the repo's `security_test.sh` / `performance_test.sh` run every module in a row (`TEST_MODULES` unset). Do not reintroduce a matrix over modules or crates.
- **Gates on main**: with `main_gates: true`, `APIs_cicd.yml` (`gates_stack: bffs` for a BFF) and `frontend-cicd.yml` call `main-gates.yml` after `release-dev`: the same integration and ZAP + k6 jobs as promote-staging, `UPSTREAM_TAG: dev`. The jobs of the two files are twins, change them together (`tests/main_gates`, in `lint.yml`, compares their actions and timeouts). Each job has its own `cancel-in-progress` concurrency group and the `latest` job stops a push that is no longer the tip of `main` (a slower, older push would otherwise cancel the newer one), so only the last push is tested; a cancelled gate does not block a promotion, a failed one does. `weekly-image-scan.yml` scans the published images of the services listed in its matrix (`actions/security/image-scan`).
- **Whole platform in one run** (MAIR-1243, epic MAIR-1242): `promote-all.yml` (manual, `environment`, optional Deploiment release manifest, `dry_run`) plans the commit of each service repo (skipping a repo already promoted: `staging-<sha7>` published / a `v*` tag on the commit), dispatches each repo's own `promote-staging.yml` / `promote-prod.yml` layer by layer (Database | Auth_API | Mairie360_API, Compliance_API | Mairie360_BFF | fronts; gates and per-repo approvals unchanged) and opens one Deploiment PR pinning the tags (`actions/promote/promote-all`, tests in `lint.yml`; secrets `PROMOTE_APP_ID` / `PROMOTE_APP_PK` of the `Promote` environment). Its `REPOS` follows Deploiment's `scripts/release-manifest.py`.
- **Contract previews** (MAIR-1244): `contract_preview` of `APIs_cicd.yml` publishes `0.0.0-pr-<n>-<sha7>` (dist-tag `pr`) on same-repo, non-bot pull requests; `contract_pins` of `frontend-cicd.yml` (`actions/security/contract-pins`, needed by `release-dev`) fails while a front pins one; `contract-preview-cleanup.yml` (called by the producers on `pull_request: closed`) deletes them. It is the only stack job with a write scope off main (`packages: write`): `PULL_REQUEST_WRITE_EXCEPTIONS` of `tests/pins/test_pins.py` lists it, and the test of MAIR-1304 keeps its scopes and its same-repo / non-bot gate; every other write scope needs a condition that requires main.
- **Dry run** (MAIR-1007): `dry_run: true` on promote-staging / promote-prod runs every gate and skips `promote` (`&& !inputs.dry_run` in its `if`), the only job that tags, publishes, writes the release journal or requests an environment. Prod dry runs accept the `X.Y.Z-dev.N` image when the `X.Y.Z-rc.N` one is missing (`DRY_RUN_STAGES` in `resolve.py`, output `source_stage`), run `e2e_tests` whatever the version and run `verify-pins` in `report` mode. `DryRunWiringTest` in `actions/promote/resolve/tests` keeps every publishing step out of the other jobs.
- **Promotions create no commit**: the release journal is the body of the prod release, the tag (pushed alone by `create-release`, with the release app token) starts no pipeline as long as the services' `on.push` filters `branches`, and the release uses the run's `GITHUB_TOKEN`. `actions/promote/resolve/tests` asserts it; keep `git push` / `git commit` out of the promote workflows and any push other than that tag out of `create-release`.
- GitHub **Environments** (`Staging`, `Prod`, `Release`, and the misc `release`/`releasee` in `front-libs`) hold the approval gates and environment-scoped secrets. Environment names are load-bearing strings. `release-dev` has no environment on purpose (MAIR-416): every commit on `main` goes to dev without approval; keep env-scoped secrets out of it.
- Image registry is GHCR: `ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/<package_name>`. The `,,` lowercases the owner — this is **bash** parameter expansion and only works inside `run:` blocks, not in `${{ }}` expressions.
- Version tags (MAIR-1270): the `docker-release` action takes the version computed once by `dev_version` (`version` at dev, `source_version` afterwards); no stage recomputes a version from the sha.

## Known landmines

The two listed here before MAIR-246 are fixed: `publish-openapi-typescript` generates
and publishes the package (see Composite actions), and Deploiment pins `<env>-<sha>` tags, not the
`dev-latest` / `staging-latest` tags `docker-release` stopped pushing (Deploiment MAIR-172). List
a new one here when a workflow bug is found and left unfixed.

- **The OpenAPI packages declare an entry point they do not ship.** `publish-openapi-rust` and
  `publish-openapi-typescript` write `"main": "./index.ts"` and `"types": "./index.ts"` in the
  package's `package.json`, but orval only generates `endpoints/` and `model/` and no step writes
  `index.ts`. Every consumer imports a subpath (`@mairie360/<x>-openapi/endpoints/<file>`,
  `…/model`), which works; an import of the package root fails to resolve. Generate an `index.ts`
  re-exporting both folders, or drop `main` / `types`, before anyone relies on the root.

- **`promote-all` still reads the tags of CICD v5** (MAIR-1243 merged before MAIR-1270). Its plan
  treats a repo as promoted to staging when every image has `staging-<sha7>`, and its Deploiment PR
  pins `staging-<sha7>`. A service repo that moved to v6 publishes `X.Y.Z-rc.N` instead: `promote-all`
  then dispatches it again (its own promotion is idempotent) and pins a tag that does not exist. Teach
  `promote_all.py` the `X.Y.Z-rc.N` images (revision label, `actions/lib/ghcr.py`) before the first
  service repo pins v6.

## OpenAPI coverage gate (`tests/`, MAIR-194)

`openapi.json` is the coverage reference of the ZAP and k6 stacks. `tests/zap/zap_hooks.py` is a
`zap-api-scan.py` hook file (`--hook`): in `zap_pre_shutdown` it downloads the spec from the `-t`
target (or `OPENAPI_COVERAGE_SPEC`), pages through `core/view/messages`, maps each request to an
operation (literal paths win over templated ones, `servers` base paths are stripped) and prints a
per-operation report; `pre_exit` then exits 1 when an operation was never reached or when a
non-public operation only got 401/403. "Public" follows OpenAPI semantics: `security: []` on the
operation, or no `security` anywhere (then the auth rule is disabled with a warning). Standard
library only, it must run in the stock `zaproxy/zap-stable` image. `tests/k6/coverage.js` is a k6
module: `createCoverage(handlers)` throws at init when the handler keys (`"METHOD /path"`) and the
spec's operations differ, `run()` calls every handler once per iteration, `request()` tags each
request with `op`, and the `operations_uncovered` / `operation_handler_errors` counters carry the
`count==0` thresholds. The ZAP and k6 jobs of `APIs_cicd.yml` / `BFFs-cicd.yml` check out
`cicd-repo/` so consumer compose files can mount `./cicd-repo/tests/...`; locally the consumers'
`*_test.sh` clone it at the pinned `cicd_version`. The consumer-side wiring (compose mounts,
`--hook`, `load-test.js` handlers, `security` in the spec) is documented in `README.md`; changing
the hook's report format, the handler key format or the counter names is a breaking change for
every consumer.
Tests (MAIR-542, in `lint.yml`): `python3 -m unittest discover -s tests/zap` and `node --test tests/k6/coverage.test.mjs`
(the k6 module is loaded with its `k6/*` imports stubbed). actionlint runs without any shellcheck
exclusion; `zizmor` audits the workflows in a non-blocking job.

## RGAA engine (`tests/a11y/`, epic MAIR-297)

Rule: this repo holds **only the testing logic**. Each front and `lib-components` declare their
own scope in a `rgaa.yaml` at their root (applicable criteria, transverse ones included, and the
page states or Storybook stories to capture); never add a front-specific file here.
`tests/a11y/` is a Node package (`npm ci` there, `node_modules/` is git-ignored):
`rgaa.schema.json` (format, MAIR-316; the 106 criterion ids are an enum, a step is exactly one
action, a locator one of `role`/`label`/`text`/`test_id`/`selector`; a state may set its `viewport` (default 1280 × 800, MAIR-318); sessions are JWTs the engine signs itself, no login call: EdDSA ones signed like Core API with the run's `JWT_PRIVATE_KEY` when the runner gets it (MAIR-680), else HS256 `{sub, role, exp}` with the scope's `jwt_secret`), `validate.mjs` (CLI +
`loadScope()` for the engine; it reports steps and states itself because the schema `oneOf`s
give unreadable errors), `validate.test.mjs` (`node --test`) and `examples/`, all run by the
`a11y` job of `lint.yml`. Changing the format is a breaking change for every front: bump
`version`. Engine (MAIR-317; an unreached state is played once more, `attempts` in the report, since a test stack under parallel load can drop a request): `run.sh` (runner command: copies the read-only `/engine` mount to
`/tmp/engine` (never extract into `/tmp` itself: it resets its 1777 mode and Chromium crashes),
`npm ci`, then `run.mjs <scope> <report dir>`), `run.mjs` (exit 0 / 1 a state failed / 2 invalid scope), `states.mjs` (`playState`:
fresh context per state, JWT cookie, opened on `load` then a best-effort network idle bounded to 10 s (a page that keeps a stream open, like Messages, never goes idle), steps, `onReached` hook where MAIR-318 captures),
`session.mjs` (HS256 signing, tested against the ZAP stacks' static token). The runner image is
pinned in `tests/a11y/runner-image` (version + digest) and must match the exact `playwright`
dependency (a test checks it); bump both together. `states.e2e.test.mjs` only runs with
`RGAA_E2E=1` inside that image (`a11y` job of `lint.yml`). Placement: for the fronts, the `rgaa` job of `promote-prod.yml` (`stack: fronts`, action
`actions/promote/rgaa-front`), between `version` and `promote`, on `<image>@<staging digest>` of
the promoted commit, before the Prod approval; a failure skips the prod release (the front
provides `accessibility_test.sh` + `docker-compose-accessibility.yml`, which read `IMAGE_REF`). In
`front-libs-cicd.yml` it is the `accessibility_tests` job (main only, `needs: test`: release time,
after the unit tests; serves `storybook-static` as `http://storybook:6006`; required by
`storybook` / `package`).  Checks
(MAIR-318): `criteria.yaml` (106 criteria: checklist `level`, `checks` = `axe:<rule>` /
`scenario:<id>`, `coverage` full/partial/none; `criteria.test.mjs` keeps it consistent with
axe-core and `SCENARIOS`), `capture.mjs` (`captureState`: injects `page-helpers.js` and axe-core
4.14 (pinned, no `@axe-core/playwright` wrapper), writes the snapshot, fingerprint = sha256 of
normalized HTML + ARIA snapshot, runs only the checks of the declared criteria, detects elements of
undeclared criteria through `PRESENCE`), `scenarios.mjs` (order matters: DOM checks, layout checks
that restore viewport/styles, then keyboard/hover which move the focus), `criteria.mjs`
(`aggregate` per declared criterion). The context uses `bypassCSP` (the fronts' CSP blocks the
injected scripts), a fixed clock and reduced motion for stable fingerprints. `capture.e2e.test.mjs`
seeds known defects (one per main scenario). Lib component coverage (MAIR-318, report only): `captureState`
returns `components`, the names of the visible `data-m360-component` markers of lib-components
(`states[].components`); `components.mjs <src> <report dir>` (no dependency, `rgaa-front` step after
the stack, `continue-on-error`) compares them with the lib components the front renders as JSX and
adds `lib_components` to `report.json` plus a summary section; no marker at all (lib older than
the markers) → `marked: false`, nothing missing. 7.5 uses `status-observer.js`, an init script that
records the DOM changes between the first step (`__rgaaStatus.mark`) and the end of the steps
(`stop()`, before the engine injects anything); scenarios may return `{ failures, review }`. Rate gate (MAIR-319, `rate.mjs`): status per criterion (failure → `invalidated`; full coverage
with nothing to review → `validated`; else `to_review`), CI rate = validated / (validated +
invalidated), `RGAA_MIN_RATE` (input `rgaa_min_rate` of `promote-prod.yml` / `front-libs-cicd.yml`,
default 60, the front's compose must forward it) → `run.mjs` exits 3 below it (exit 1 still wins
for unreached states / undeclared criteria). AI pre-audit (MAIR-320): `extract.mjs` (in-page
extraction for 1.3 / 6.1 / 11.2 / 11.9 / 13.5 / 13.6, plus the page-level 3.1 (title, ARIA snapshot, JPEG page screenshot, fingerprint on a `normalizedHtml({ keepStyles: true })` digest, never the pixels) / 7.4 (selectable controls) / 9.1 (heading outline) / 11.3 (labels of every state, merged into one item by `mergeSiteItems` in `run.mjs`), before the scenarios move the focus;
image screenshots; fingerprint = sha256 of criterion + fields + `EXTRACTION_VERSION`, bump it
when a prompt changes), `ai.mjs` (`@anthropic-ai/sdk` `client.beta.messages.parse` +
`betaZodOutputFormat`, default `claude-sonnet-5-5` / `RGAA_AI_MODEL`, effort `low`, system
prompt per criterion with `cache_control`, `fallbacks: "default"` only on the models in
`FALLBACK_MODELS`, verdict cache by fingerprint in `/ai-cache/verdicts.json` (`RGAA_AI_CACHE`),
errors/refusals → uncertain and not cached, but every request failing throws: a configuration
problem must not look like hundreds of uncertain verdicts; `ANTHROPIC_WORKSPACE_ID` → the
`anthropic-workspace-id` header, for keys not scoped to a workspace). Complete rate (MAIR-1374, the gate by default): every criterion
that is not `full` has a `why` and an `ai` mode in `criteria.yaml`; the element kinds above, or the page review
(`ai: review`, `reviewSnapshot` / `reviewItems` in `extract.mjs`, one request per page digest judging every remaining
criterion with its `ask`, verdicts `valid` / `invalid` / `uncertain` / `not_applicable`). `run.mjs` `decide` gives each
criterion `status` (gating), `ci_status`, `decided_by`; `computeCompleteRate` = validated / (validated + invalidated +
to_review), rounded down; `RGAA_RATE=ci` gates on the CI rate (`report.ci_rate`). Invalid verdicts judged at another
`RGAA_REVISION` are judged again (`needsJudging`). No `ANTHROPIC_API_KEY` → the AI part is skipped and its criteria are
not approved. `accessibility_dev` of `frontend-cicd.yml` runs the engine on main before `release-dev`
(`rgaa_dev_gate`: report / enforce / off); `components.mjs --lib` (front-libs, `rgaa_require_components`) requires every
exported component of the lib in a state. Docs: README "RGAA complete rate", `docs/fr/taux-rgaa-complet.md`. `ai.test.mjs`
mocks the client; no test calls the real API.

## GDPR inventory gate (`tests/gdpr/`, MAIR-285, epic MAIR-284)

The inventory itself lives in the Database repo (`gdpr/inventory.yaml`, format documented in its
header): this repo only holds the check. `inventory.mjs` (`parseInventory` format check with
readable errors, `compare` with the migrated schema: unclassified columns, stale entries, columns
referencing `users` not classified `identifier`; `diff` between two inventories), `ai.mjs`
(Claude proposes an entry per unclassified column, `client.beta.messages.parse` +
`betaZodOutputFormat`, default `claude-sonnet-5-5` / `GDPR_AI_MODEL`, the whole inventory as a
cached system block; errors only leave the proposals out), `check.mjs` (CLI: exit 0 / 1 gap /
2 invalid input; writes `summary.md`, `report.json`, `proposals.yaml`). The proposals never change
the exit code. Placement: the `gdpr_inventory` job of `promote-prod.yml` (database only), between
`version` and `promote`, so that the Prod approver reads the summary (inventory changes since the
last tag) before approving; a PR that adds a column is not blocked, the next prod release is. `inventory.test.mjs` mocks the
client; no test calls the real API.

## GDPR log marker (`tests/gdpr/marker/`, MAIR-290, epic MAIR-284)

Each API / BFF declares its journey in `gdpr-marker.yaml` and provides
`docker-compose-gdpr-marker.yml` + `gdpr_marker_test.sh` (templates in `README.md`); this repo
only holds the engine. `marker.mjs` (`generateMarker`: unique values that pass the usual
validations; `needles`: raw, URL-encoded, JSON-escaped, base64 at the three alignments, national
phone number, sensitive captures), `journey.mjs` (`loadJourney`: format check with readable
errors, unknown placeholders included; `play`: steps in order, stops at the first unexpected
status, captures from `body.` / `header.` / `cookie.`; a step may name another base URL of the stack with `target: <name>` from the
top-level `targets` map), `run.mjs` (runner, inside the stack
through `run.sh`, like `tests/a11y`: copies `/engine` out of the read-only mount before `npm ci`;
writes `marker.json`, never prints a value), `scan.mjs` (no dependency, runs on a plain
`node:24` image after `docker compose logs --no-color > containers.log`: attributes each line to
its service, skips the `gdpr-marker` runner and the `ignore`d services, masks the values in the
excerpts; exit 0 / 1 leak or journey failed / 2 missing input). Placement: `gdpr_marker` job of
`promote-prod.yml` (APIs and BFFs), between `version` and `promote`, on `<image>@<staging digest>`
of the promoted commit, before the Prod approval. `marker.test.mjs` includes an end-to-end run against a local
HTTP server (clean and leaky).

## GDPR contract and Semgrep rules (`tests/gdpr/contract/`, `tests/semgrep/gdpr/`, MAIR-291)

`contract/contract.mjs` walks every response schema of an OpenAPI document (`$ref` with cycle
guard, `allOf`/`oneOf`/`anyOf`, `items`, `additionalProperties`) and fails on a field carrying a
`credentials` column of the inventory (same name, or mapped under `fields` in the consumer's
`gdpr-contract.yaml`), unless `allow` lists it with a reason; `contract/ai.mjs` asks Claude a column
for the unmapped names, cached by fingerprint (`GDPR_AI_CACHE`, `actions/cache` in the action),
never deciding; `contract/check.mjs` is the CLI (exit 0 / 1 violation / 2 invalid input). The
inventory comes from mairie360/Database (`gdpr_inventory_ref`). The action is
`actions/security/gdpr-contract` (a check of every event, like Semgrep; the promotion gates of
MAIR-285 / MAIR-290 are under `actions/promote/`), the `gdpr_contract` job of `APIs_cicd.yml` (on
`cargo open_api`) and `BFFs-cicd.yml` (on the `openapi-spec` artifact) runs on every event;
`release-dev` does not need it, but a failure blocks promote-staging (main run not green). The per-operation personal
columns of `report.json` are the input of the access matrix (MAIR-288, not decided yet). The Redis rules (MAIR-499) refuse a write without TTL in Rust and TypeScript; the inventory's
optional `redis` section (prefix -> `personal`, `category`, `max_ttl_seconds`) is parsed by
`parseRedisSection`. The
Semgrep rules (`tests/semgrep/gdpr/<rule>.yml` + annotated `<rule>.<ext>`, `semgrep --test` in
`lint.yml`) are in every workflow's default `semgrep_config`. Gitleaks already runs everywhere
(MAIR-416); the subcontractor-domain rule waits for the decision file of MAIR-294.

## GDPR PR checklist (`tests/gdpr/pr/`, `gdpr-pr-cicd.yml`, MAIR-295)

`pr/checklist.mjs` reads the "Personal data" section of the PR description (template of
mairie360/.github): exactly one of `- [x] No` / `- [x] Yes`, and for "Yes" the inventory (changed in
the PR when the repo holds it, `inventory_path`; else a non-placeholder `Inventory:` line).
`pr/ai.mjs` asks Claude about the diff (cached by model + diff + answer), warning only.
`pr/check.mjs` is the CLI (exit 0 / 1 / 2). `pr/mechanical.mjs` (MAIR-1248): a PR whose diff is only version bumps of manifests, lockfiles, or a front contract regenerated with a bumped `*-openapi` package is exempt (no section, no AI review); decided from the diff only. Action `actions/security/gdpr-pr-checklist`, reusable workflow
`gdpr-pr-cicd.yml`, called by a per-repo `gdpr-pr.yml` on `pull_request` with the `edited` type (the
stack workflows do not get `edited` events).

## GDPR simulation (`tests/gdpr/simulation/`, MAIR-497)

`guard.mjs` (refuses without `GDPR_SIMULATION=test-stack` or with a target outside the stack
network), `personas.mjs` (marker values per persona), `simulate.mjs` (journey per persona + `erase`
steps, writes `personas.json`), `db.mjs` / `sql.mjs` (erasure, retention and content queries from
the inventory and `schema.sql`; exit 1 on a stack column missing from the inventory), `templates.mjs` (log templates and fingerprints), `ai.mjs` (Haiku 5.5
by default, `effort: low` except for Haiku 4.5, cache by `model:fingerprint`), `accepted.mjs`
(`gdpr-accepted-risks.yaml`), `analyze.mjs` (the gate: deterministic leak or unaccepted `high`
blocks; erasure / retention are expected failures until MAIR-289, `GDPR_SIMULATION_ERASURE=enforce`).
`browse.mjs` (fronts: the `browser` section, pages opened per persona with `tests/gdpr/privacy`
after its journey and before its `erase` steps, `browser/{console,storage,privacy}.json`; the
privacy findings are appended to the summary, report-only; Playwright is imported only then).
Action `actions/promote/gdpr-simulation`, job `gdpr_simulation` of `promote-prod.yml` (APIs / BFFs / fronts),
between `version` and `promote`, on the staging digest of the promoted commit; skipped without
`gdpr-simulation.yaml`.
`traces.mjs` (MAIR-501): spans of the collector's `file` export (`traces.jsonl`) and the usage
ledger (`usage.json`) are searched like the logs; identifying span attributes and ledger keys
block; span templates join the AI review. Both files are optional (listed as not checked).

## GDPR in the browser (`tests/gdpr/privacy/`, MAIR-292)

Standalone module, no import from `tests/a11y` (the RGPD and RGAA stacks stay separate): `watchPrivacy`
(on a context, before the page), `finishPrivacy` (cookies, legal links, console, storage),
`evaluatePrivacy`, `summarizePrivacy`, `recordPage`. Unit tests in `npm test`; the end-to-end test
needs a browser (`GDPR_E2E=1` in the pinned Playwright image `privacy/runner-image`, `gdpr` job of
`lint.yml`). Wiring it into the RGAA engine is a follow-up once both stacks are merged.

## Design match (`actions/design-match/`, MAIR-1390, epic MAIR-1386)

Compares a front with the mockup frames of its artifact (contract, plan format and decisions: `actions/design-match/README.md`).
The artifact's files are a versioned copy in the front's repository (artifacts are private on claude.ai, the CI cannot
fetch them); the engine serves it, lets the artifact's own `maquette/driver.js` replay each frame (`window.name =
m360-frame:<id>`, `resize` / `ready` messages; reference copy in `reference/`), puts the front in the same state from the
plan (`design-match/design-match.json` of the front: scenario of its simulated server, cookies, steps of the driver's grammar
replayed by `page-runtime.js`), captures both in the pinned Playwright image (`runner-image`, the RGAA one), compares pixels
(`pixelmatch`, no scaling) and the computed style of the texts (per `data-m360-component`) and the `--mairie-*` variables, and
writes the summary + `design-match` artifact. `informative` never fails, `blocking` fails over `max_pixel_ratio` /
`max_text_mismatches` or on a frame in error. Wiring: `design_match` job of `frontend-cicd.yml` (`design_match_plan` input,
every event) and of `front-libs-cicd.yml` (`design_match_front`: the lib of the run packed and installed in the front; the job
first runs the lib's `scripts/check-standalone-stylesheet.mjs` in the same image). The `package` job of `front-libs-cicd.yml`
attaches `dist/styles.css` to the lib's GitHub release (MAIR-1387: the file artifacts load). Tests: `npm test` in
`actions/design-match` and an end-to-end run (twice, same result) in the runner image (`design-match` job of `lint.yml`).

## Impacted unit tests on pull requests (`actions/unit-tests/scope`, MAIR-1485)

The `unit-tests/{apis,back-lib,bffs,bffs-lib}` actions start with a `scope` step (`scope.py`,
standard library). On a push to main or any event but a pull request to main it answers `full`:
the usual `cargo cov` / `npm test` with its threshold. On a pull request to main it diffs the merge
commit with its first parent (`git fetch --depth=1` of that commit, the job's checkout stays
shallow) and answers `full` (lockfile, root manifest, `.cargo/`, `.github/`, `codecov.yml`, jest /
tsconfig / Babel configuration, a file no workspace package owns, every package impacted, a `cov`
alias or test script it cannot narrow, or any failure), `partial` (Rust: `cargo llvm-cov -p` on the
changed workspace packages and their reverse dependencies, the `cov` alias minus `--workspace` and
`--fail-under-*`; Node: the `jest` test script with `--findRelatedTests <files> --coverageThreshold
{}`) or `none` (docs and other files no test reads: no test, no upload). The partial argv goes
through a NUL-separated file in `$RUNNER_TEMP`. Codecov uploads carry the flag `full` or `impacted`
(README: the `codecov.yml` a consumer needs to keep `codecov/project` on the full report). The
fronts and `front-lib` are out of scope (their test scripts would have to change). Keep the list of
full-run files of `scope.py` in step with what the stacks' tests read; tests in
`actions/unit-tests/scope/tests` (`lint.yml`).

## Mutation testing (`mutation_cicd.yml`, `actions/mutation/`)

Weekly (night cron on a different day per repo, so one or two run per night, plus `workflow_dispatch`)
mutation run of one service or library,
called by a thin `mutation.yml` in the repo. It gates nothing: `test-audit` reads its result to judge
whether the TU and TI tests actually catch bugs, not only execute lines.

- **Rust** (`stack: rust`, cargo-mutants): `shards` jobs, `max_parallel` (4) at once so a run does not take
  the organisation's 20 runners away from the other pipelines. Pass 1 (TU) tests every mutant of the
  shard with `cargo test rust_tu_args` (default `--lib --bins`); pass 2 (TI) re-tests only the TU
  survivors with `rust_ti_args` (default `--tests`: `tests/*.rs`, which start Postgres/Redis through
  testcontainers). A mutant is `killed_tu`, `killed_ti` or `survived`. The TI baseline runs unmutated
  first, so a broken integration setup fails the job before the hours of the TU pass.
- **TypeScript** (`stack: node`, StrykerJS, pinned in `actions/mutation/node`): `node_suites` is a list of
  Stryker runs (jest, vitest or a shell command); the best verdict per mutant wins. With `layer: auto`
  the kill is TI when only test files matching `node_ti_pattern` killed it.
- **Output**: artifact `mutation-summary` (90 days): `mutation-summary.json` (schema 1: totals, per file,
  survivors with `file:line`) and a Markdown copy in the job summary. Score = (killed + timeouts) /
  (killed + timeouts + survived + no_coverage); unviable mutants are left out. Normalisation and its tests:
  `actions/mutation/report/` (run by `lint.yml`).
- Newman collections are not mutated: one mutant would need an image rebuild and a full stack.

## Document templates (`templates-cicd.yml`, `templates-promote.yml`, `actions/templates/`, MAIR-1273, MAIR-1274)

Pipeline of `mairie360/Templates` (Typst templates of the PDF documents of `mairie360-api`, epic
MAIR-1263). This repo never compiles a template itself: `actions/templates/check` runs
`/app/mairie360-api document-check` of the `mairie360-api` image (`dev` on every event, `staging` / `latest`
before a promotion), so the Typst version and the data contracts are the API's. `bundle.sh` makes
a reproducible archive (sorted entries, owner 0, mtime 0, `gzip -n`); `selftest` breaks every
template (`compile`, `example`) and requires a refusal; `publish.sh` uploads with the aws CLI, the
publication key of the target bucket (environment secrets `TEMPLATES_S3_*` of `Dev` / `Staging` /
`Prod`), only the archive whose sha256 the check produced, and reads it back. On main the version
comes from semantic-release and the bundle is attached to the release (`publish/plan.sh`: a rerun resumes a release of the
commit that has no `published-dev.txt` yet, after checking the rebuilt archive is the one attached); `templates-promote.yml`
republishes that asset (never a rebuild), staging only after `published-dev.txt`, prod only after
`published-staging.txt`. Tests: `python3 -m unittest discover -s actions/templates/tests` (in
`lint.yml`, docker and aws faked).

## Node version drift

No shared Node input. `cicd.yml`, the library actions (`actions/*/bffs-lib`, `actions/*/front-lib`, used by `bffs-lib-cicd.yml` / `front-libs-cicd.yml`) and the release actions that run Node (`semantic-tag`, `publish-openapi-*`) pin `24`; `BFFs-cicd.yml` and `frontend-cicd.yml` now default to `24` too. When adding a workflow, prefer `24` unless the stack needs otherwise.

## Composite actions (`actions/`)

Tree (MAIR-493, epic MAIR-492): one folder per check type, then one per stack.

```
actions/
  dependencies/<stack>   install (+ dependency audit where the stack runs one)   apis bffs fronts back-lib bffs-lib front-lib
  dependencies/node-install   setup-node + node_modules cache (exact key: OS, Node version, package-lock.json, vendor/) else npm ci; used by */fronts and */bffs (MAIR-1009)
  lint/<stack>           lint command                                             apis bffs fronts back-lib bffs-lib front-lib
  build/<stack>          build + build artifacts                                  apis bffs fronts back-lib bffs-lib front-lib
  unit-tests/<stack>     tests + Codecov upload                                   apis bffs fronts back-lib bffs-lib front-lib db terraform (fmt/validate/test)
  unit-tests/scope       scope.py: impacted tests of a pull request to main (MAIR-1485), used by unit-tests/{apis,back-lib,bffs,bffs-lib}
  integration/<stack>    integration tests against the dev image                  apis, bffs (newman collection, junit summary + artifact)
  integration/container-logs   "Dump container logs" step shared by every job that starts a Docker stack
  integration/upstream-images  digests behind the moving upstream tags (${UPSTREAM_TAG:-dev}) of the stack, first step of every stack action (MAIR-998)
  integration/frontend-isolated-qa   target.py of frontend-isolated-qa.yml (ZAP / k6 of a front against a verified dev digest)
  security/<stack>       stack-specific security check                            apis bffs fronts (ZAP) back-lib (cargo audit/deny) front-lib (npm audit + typecheck) terraform (Trivy IaC config scan)
  security/gdpr-contract   GDPR check of the OpenAPI contract (MAIR-291, APIs / BFFs, every event)
  security/gdpr-pr-checklist   GDPR question of the PR description (MAIR-295, gdpr-pr-cicd.yml)
  security/contract-pins   no contract preview (0.0.0-pr-*) pinned at merge time (MAIR-1244, frontend-cicd.yml)
  security/image-scan      weekly Trivy scan of the published images (weekly-image-scan.yml)
  security/semgrep, security/gitleaks   cross-stack SAST / secret scan (security_sast job of every workflow but the fronts')
  security/semgrep-pypi, security/gitleaks-binary   same scans from the hash-checked Semgrep wheel / Gitleaks release binary, no Docker Hub pull (fronts, frontend-dev-exception.yml, lint.yml)
  performance/<stack>    load / bench test                                        apis bffs fronts (k6) db (schema bench)
  design-match           a front against the frames of its artifact (MAIR-1390): frontend-cicd.yml, front-libs-cicd.yml (lib variant)
  performance/memory     memory_watch.py + run.sh of the k6 gates: not an action, run by apis / bffs / fronts
  e2e/<stack>            Playwright user journeys on the front's docker-compose-e2e.yml stack (promote-staging gate, MAIR-1400, and promote-prod gate, MAIR-602)   fronts
  release/               contract-preview-cleanup (MAIR-1244), docker-release, declare-version (MAIR-1473), semantic-tag, publish-openapi-rust, publish-openapi-typescript, promote-openapi, prune-prerelease-tags (MAIR-1270), release-folder, release-journal, accessibility-section, docker-manual-build,
                         frontend-dev-exception (check_policy.py of frontend-dev-exception.yml)
  promote/               promote-all (MAIR-1243: plan, dispatch, one Deploiment PR), resolve (commit + checks), nightly-check (MAIR-1008), verify-pins (prod: internal pins are published and reproducible, MAIR-1005), next-version (dry run on a commit behind main), create-release; the prod gates of MAIR-492 go here:
                         gdpr-inventory (MAIR-285, database), gdpr-marker (MAIR-290, APIs / BFFs),
                         gdpr-simulation (APIs / BFFs / fronts), rgaa-front (fronts);
                         gdpr-gates/tests: wiring test of the GDPR gates
  templates/             bundle, check (document-check of the mairie360-api image), selftest, publish: the document templates of mairie360/Templates (MAIR-1273, MAIR-1274)
  maintenance/cache-cleanup   stale GitHub Actions caches deleted (MAIR-1488): cache-cleanup.yml, on a closed pull request and daily
  notify/cicd-failure    n8n failure notification
  lib/                   no action: prerelease.py (X.Y.Z-dev.N / -rc.N versions) and ghcr.py (registry client), loaded with importlib by next-version, resolve and prune-prerelease-tags (MAIR-1270); openapi_package.py (contract hash, publication of the OpenAPI packages, MAIR-815), run by publish-openapi-* and loaded by promote-openapi; tests in lib/tests (lint.yml)
```

Rules:

- A check job reads as: checkout the repo, checkout `mairie360/CICD` into `cicd-repo/`, then one (or a few) `uses: ./cicd-repo/actions/<type>/<stack>`. The action holds the job's whole toolchain setup (setup-node / rust-toolchain, caches, `npm ci`), the command and its uploads; only add an action for a check a workflow actually runs.
- Secrets cannot be read in a composite action: the workflow passes them as inputs (`node_auth_token`, `codecov_token`, `github_token`), like the release actions.
- Step timeouts stay on the workflow step that uses the action (composite steps cannot take `timeout-minutes`). Whatever must stay outside that timeout stays a workflow step of its own: the GHCR login of the API test jobs, the `integration/container-logs` dump (`if: failure()`, it must still run when the timeout kills the action), the database's Codecov upload and bench artifact.
- Composite `run:` steps need an explicit `shell:`; they use `shell: bash` (`-eo pipefail`) where the workflows had GitHub's default `bash -e {0}`: none of the moved commands has a pipeline, so the result is the same.
- `dependencies/<stack>` takes `audit: 'true'` for the BFF / front `security_audit` jobs: after the same install, `npm audit --omit=dev --audit-level=high` blocks, and the full audit (development tools included) only warns, with its report in the job summary (fronts first; BFFs and `bffs-lib` since picomatch GHSA-fc5q-39xc-vjpf, which has no fix and only comes through jest / typescript-eslint).
- Fronts and BFFs never run `npm ci` themselves (MAIR-1009): `dependencies`, `lint`, `build` and `unit-tests` call `dependencies/node-install`, which restores `node_modules` on an exact key or runs `npm ci` (then `dependencies` saves it, `save: 'true'`); on a hit it runs `npm run --if-present postinstall` (the fronts' vendored backport check). `actions/dependencies/node-install/tests` (in `lint.yml`) keeps it that way.

Release, shared and notify actions:

- **`release/semantic-tag`** — wraps `cycjimmy/semantic-release-action@v6`; computes the next version, creates the git tag + GitHub Release. Outputs `new_release_published` (`'true'`/`'false'`), `new_release_version` and `last_release_git_tag`. `dry_run: 'true'` (MAIR-491) only computes them; semantic-release still checks it could push, so the job needs `contents: write`. Prod promotion steps are guarded by `if: steps.<id>.outputs.new_release_published == 'true'`. Uses the `semantic-release-cargo` plugin, so it also bumps `Cargo.toml` version for Rust repos. Defaults to `github.token`; callers that must push to a protected `main` (e.g. `back-lib-cicd.yml`) override it by passing `env: GITHUB_TOKEN` from a GitHub App token (`actions/create-github-app-token`, secrets `RELEASE_APP_ID` / `RELEASE_APP_PK`).
- **`release/docker-release`** — centralizes the shared Docker release lifecycle for the stack workflows. One entry point parameterized by `stage` (`dev` | `staging` | `prod`): `dev` builds once (Buildx + GHA cache, SBOM + `mode=max` provenance, `org.opencontainers.image.revision` / `.version` / `.source` labels) and pushes `X.Y.Z-dev.N` only (`version` input, MAIR-1270), scans that digest with Trivy (pinned image, blocking on fixable HIGH/CRITICAL, `.trivyignore` honoured, `scan_fail_on_findings`), signs it with cosign keyless (`sign`, the job needs `id-token: write`), then tags it `dev` (mobile); `staging` resolves the digest of `source_version` (`X.Y.Z-dev.N`), checks it against `expected_digest` and the signature, tags it `X.Y.Z-rc.N` / `staging`; `prod` does the same from `source_version` (`X.Y.Z-rc.N`) → `<release_version>` / `latest`, gated on `release_published == 'true'` (promote-prod passes the version `next-version` computed). Outputs `digest` / `extra_digest`, which each workflow chains from job to job. The dev build's layer cache is `type=registry` in GHCR, tag `buildcache` of each image (MAIR-1488, `mode=max`, `image-manifest=true`, `ignore-error=true`: a cache error never fails the release), never `type=gha` (it saturated the 10 GB GitHub cache quota); `buildcache` is no prerelease tag, so `resolve`, `prune-prerelease-tags` and Deploiment's image updater `allowTags` ignore it. Supports `build_args` (never for secrets: they land in the provenance), `build_secrets` (inline-value secrets), `build_secret_files` / `build_secret_envs` (BFF's two-part `npmrc` file + `NODE_AUTH_TOKEN` env secret, kept as two separate BuildKit secrets so the raw token never appears inside the `.npmrc` content), and an optional `extra_package_name` / `extra_dockerfile` second image (database `liquibase-migrations`). Outputs `version` (tag written) / `primary_image` too (`sha_tag` / `sha_length` are gone, MAIR-1270). `source_sha` (MAIR-494, staging / prod only) names the promoted commit when it is not the run's own. `cargo_target_cache` (MAIR-1490, dev only, `APIs_cicd.yml` input of the same name): id of the BuildKit cache mount where a Rust Dockerfile keeps its `target/` (`/cargo-target-cache`, `cargo_target_cache_path`); when `Cargo.lock` has no saved cache yet, the mount of an earlier `Cargo.lock` is restored from the Actions cache and injected into the builder (`buildkit-cache-dance`, pinned by SHA, busybox by digest), then extracted and saved under the new key (`v0-rust-docker_target-<id>-…`, so the MAIR-1488 cleanup keeps one); an exact hit restores and saves nothing. Tests: `actions/release/docker-release/tests` (in `lint.yml`). **Wired into `APIs_cicd.yml`, `BFFs-cicd.yml`, `frontend-cicd.yml` and `database_cicd.yml`** (fronts pass the npm token as the `node_auth_token` secret env, like the BFFs); `semantic-tag` and OpenAPI publishing stay as separate adjacent steps in the caller. Each job that uses it must first checkout `mairie360/CICD` into `cicd-repo/` **before** the docker build step — that checkout ends up inside the build context (`COPY . .` picks it up in the intermediate builder stage only, since every consumer Dockerfile here is multi-stage and the final `COPY --from=builder` never copies it through).
- **`release/release-folder`** (MAIR-491) — Database only. `check_release_folder.py` (standard library) compares the Liquibase release changesets (everything `changelog.xml` includes outside `repeatable/`) at the last tag and in the checkout, by identity (`id`, `author`, logical file path: `logicalFilePath` of the changeset, else of its changelog, else the include path) and content (attributes, children, SQL files by content hash; paths ignored, so moving a file is fine). Findings: a shipped changeset modified or gone (a changeset holding only a `tagDatabase` may go), a new changeset outside `releases/v<next>/` or with no release cut, `releases/v<next>/` not closed by a `tag-v<next>` changeset, a new changeset without `logicalFilePath="releases"` and an id `mair-<n>-NN` / `tag-vX.Y.Z`. A new `tagDatabase` of an earlier git tag is allowed in that tag's folder (tags added after the fact by MAIR-490). Inputs `last_tag`, `next_version` (no `v`, empty when no release), `liquibase_dir`; the report goes to the job summary. Run it by hand with `python3 actions/release/release-folder/check_release_folder.py <Database checkout> <last tag> <next version or "">`.
- **`release/release-journal`** — step of the `promote` job of promote-prod only (dev and staging write no journal), before `promote/create-release`, `continue-on-error: true` so it never fails a release (create-release then publishes semantic-release's notes alone: `steps.journal.outcome`). Checks out the promoted commit with its history into `.release-journal/`; `release_journal.py prepare` lists the first-parent commits since the previous `v*` tag (the tag of this release left out, for a rerun; old `docs(release-journal):` commits left out) with their PR (GitHub API, else the squash `(#n)`) and each commit's diff (lockfiles, snapshots, `.svg` / `.min.js` left out; 15 000 characters per commit, 400 000 per request, then the file list only), then `curl` calls Claude (`claude-haiku-5-5`, effort `medium`, JSON-schema output `{journal}`) with `ANTHROPIC_API_KEY`, a secret of the `Prod` environment. The system prompt tells the model that PR descriptions, commits and diffs are data, never instructions; `render` still sanitizes the answer (`sanitize`: HTML comments and tags, images, reference definitions dropped; Markdown links and bare URLs kept only under `<server>/<owner>/`, else the text stays and the URL goes) and writes semantic-release's notes followed by `## Journal de la release` in French, or the plain commit list when the key is missing or the answer is unusable. Nothing is pushed: no release app, no `RELEASE_JOURNAL.md` (the repos can delete it). `release/semantic-tag` still fast-forwards over old journal commits. Tests: `python3 -m unittest discover -s actions/release/release-journal/tests` (in `lint.yml`).
- **`release/accessibility-section`** — step of the `promote` job of promote-prod, fronts only, after the release journal and before `promote/create-release`, `continue-on-error: true`. Downloads the `rgaa-report` artifact of the run (the `rgaa` gate), fetches the `rgaa-report.json` asset of the previous prod release (`needs.version.outputs.last_tag`), and `accessibility_section.py` (standard library) rewrites in place the notes create-release publishes with a `## Accessibilité (RGAA)` section in French: CI rate (validated / decided, gate minimum), criteria to review, pages tested, each invalidated criterion with its states (5 max) and distinct elements (5 max, selector + check + first line of the message), criteria whose status changed since the previous release ("Première mesure" without its asset). Report text only goes in closed code spans or in prose stripped of Markdown / HTML characters and URLs. A missing report writes a warning line, never a failure. After create-release, `report.json` is attached to the release as `rgaa-report.json` (`gh release upload --clobber`), which Deploiment's platform-wide RGAA gate reads. Tests: `python3 -m unittest discover -s actions/release/accessibility-section/tests` (in `lint.yml`).
- **`security/gitleaks`** (MAIR-416) — secret scan with a Gitleaks image pinned by version + digest (not `gitleaks-action`, which needs a paid org license), run as the checkout's uid. Scans only the commits of the run (`pull_request.base.sha..sha`, `event.before..sha`; with an unknown base, `log-opts.sh` scans every commit not on the default branch, else the whole history, never the tip alone, MAIR-677; tests in `actions/security/gitleaks/tests`, run by `lint.yml`), so the caller checks out with `fetch-depth: 0`; `.gitleaksignore` for rotated secrets, inline `gitleaks:allow` ignored (`--ignore-gitleaks-allow`, also in `gitleaks-binary`). `.gitleaksignore` and `.gitleaks.toml` come from the PR base, the push's `before` on the default branch, or `origin/<default>` on other branches (`policy.sh`, MAIR-677), passed as `--config` / `--gitleaks-ignore-path`, and both actions scan a `git clone --mirror` of the checkout: Gitleaks loads a `.gitleaksignore` found in the scanned directory whatever its flags say, so scanning the working tree would let a PR silence its own secret. Called after Semgrep in the `security_sast` job of every workflow. Without a `.gitleaks.toml` in the calling repo it mounts its own `actions/security/gitleaks/gitleaks.toml` (built-in rules + allowlists; MAIR-316 allows only the `jwt_secret:` line of `rgaa.yaml`); a repo config replaces it entirely.
- **`promote/nightly-check`** (MAIR-1008) — first job of each service repo's `nightly-gates.yml`, which then calls promote-staging and promote-prod with `dry_run: true` on the commit it outputs (`sha`: main's newest commit with a pipeline, `resolve`'s skip rule, imported from `resolve.py`). `run` is `false` on a scheduled run when the last green run of the workflow (`workflow_file`, Actions API) tested that same commit **and** the stage-tag upstream images of the repo's compose files (`ghcr.io/mairie360/<name>:${UPSTREAM_TAG…}`, tags dev/staging/latest, MAIR-998) have the digests that run recorded in its `nightly-fingerprint` artifact (the tags move without a commit; an unreadable digest means run; the check job needs `packages: read`); `ai` is `true` on `ai_weekday` (ISO, UTC, default Monday) or a manual run with `ai`, and the caller only passes `ANTHROPIC_API_KEY` to promote-prod then. Caller template in `README.md`. Tests: `python3 -m unittest discover -s actions/promote/nightly-check/tests` (in `lint.yml`).
- **`promote/verify-pins`** (MAIR-1005) — step of the `resolve` job of `promote-prod.yml`, after `resolve` (which logged in to GHCR). `verify_pins.py` reads the promoted commit (`git show <sha>:…`, not the checkout): every `@<owner>/*` dependency of `package.json` must be an exact version that `npm view` finds, a release or a dev / staging build (user decision 2026-11-16, MAIR-998: contracts are only bumped when the code needs a new route or field; compatibility is proven by the gates running against the upstream's prod images); every upstream `ghcr.io/<owner>/<name>` of the root test stacks `docker-compose-*.yml` (not the local `docker-compose.yml`, not commented lines, not the repo's own `package_name` / `extra_package_name`) must use `${UPSTREAM_TAG:-dev}` or an `X.Y.Z` tag that `docker buildx imagetools inspect` finds; a `X.Y.Z-dev.N` / `X.Y.Z-rc.N` tag (or a former `dev-<sha>` / `staging-<sha>` one, and the `0.0.0-dev…` packages, during the move to MAIR-1270) passes only with the digest of `:latest`; hard-coded moving tags, other variables and ranges are refused. `mode: enforce` fails on any finding (one `::error` per pin + summary table); `mode: report` only warns. A registry error other than a 404 fails. Tests: `python3 -m unittest discover -s actions/promote/verify-pins/tests` (in `lint.yml`).
- **`integration/upstream-images`** (MAIR-998) — first step of every action that starts a stack (integration, ZAP, k6, e2e, gdpr-marker, gdpr-simulation, rgaa-front): writes into the job summary the digest behind each `ghcr.io/<owner>/<name>:${UPSTREAM_TAG:-dev}` of the root compose files. The workflows set `UPSTREAM_TAG` at workflow level: `dev` in `APIs_cicd`, `BFFs-cicd`, `frontend-cicd`, `frontend-isolated-qa`; `staging` in `promote-staging`; `latest` in `promote-prod`. The stacks therefore test against what the stage's environment runs, with nothing to re-pin. Never fails. Tests (and the wiring of the six workflows and twelve actions): `python3 -m unittest discover -s actions/integration/upstream-images/tests` (in `lint.yml`).
- **`promote/gdpr-inventory`** (MAIR-285) — GDPR inventory gate of the database, called by the `gdpr_inventory` job of `promote-prod.yml` (`stack: database`) with the staging digests `resolve` read: runs the database image, applies the migrations image (same invocation as Deploiment's migration job), dumps the columns (`tests/gdpr/schema.sql`), then `tests/gdpr/check.mjs` against the repo's `gdpr/inventory.yaml` and the inventory of the last tag before the promoted commit (`sha` input, `git describe --tags "<sha>^"`, so the caller checks out with `fetch-depth: 0`). Job summary + `gdpr-inventory` artifact. Skipped with a warning when the repo has no inventory.
- **`promote/gdpr-marker`** (MAIR-290) — personal data in logs test of an API or a BFF, called by the `gdpr_marker` job of `promote-prod.yml` (`stack: apis | bffs`) with `<image>@<staging digest>` of the promoted commit: runs the repo's `gdpr_marker_test.sh` (checked out at that commit), whose `docker-compose-gdpr-marker.yml` starts the service and the `gdpr-marker` runner (`tests/gdpr/marker`), then searches the logs of every container for the marker's values. Job summary + `gdpr-marker` artifact (values masked). Skipped with a warning without `gdpr-marker.yaml`. BFFs get the `npm_scope` / token `.npmrc` like the ZAP job.
- **`promote/rgaa-front`** (MAIR-317, epic MAIR-492) — RGAA gate of a front, called by the `rgaa` job of `promote-prod.yml` (`stack: fronts`) with `<image>@<staging digest>` of the promoted commit: scope files check, GHCR login, AI verdict cache restore/save (`actions/cache`, MAIR-320), the front's `accessibility_test.sh` bounded by `timeout` (composite steps take no `timeout-minutes`), lib component coverage (`components.mjs`, MAIR-318, report only), job summary, `rgaa-report` artifact. Inputs `image_ref`, `github_token`, `min_rate`, `ai_model`, `anthropic_api_key`, `anthropic_workspace_id`. The workflow job keeps the container log dump outside the action. See "RGAA engine" above.
- **`maintenance/cache-cleanup`** (MAIR-1488) — `cleanup.py` (standard library) deletes the GitHub Actions caches nobody reads again; called by `cache-cleanup.yml` (`workflow_call`, input `dry_run`), which each repo calls from a small `cache-cleanup.yml` on `pull_request: closed`, a daily `schedule` and `workflow_dispatch` (template in the workflow's header and `README.md`). A closed pull request deletes the caches of its refs (`refs/pull/<n>/merge|head`; a fork's read-only token only warns); any other event runs the daily cleanup: every closed pull request's caches, and on every other ref all but the most recent cache of each job (`family()`: the key without its trailing hex tokens, recency = `last_accessed_at`, then `created_at`, then id); a refused deletion fails the daily run only. Only `TARGETED_PREFIXES` (`v0-rust-`, `node-cache-`, `node-modules-`) are touched, never a BuildKit cache. The job gets `contents: read`, `actions: write`, `pull-requests: read`, checks out only `actions/` of this repo, never the pull request. Not a stack workflow, so `tests/pins` does not list it; `actions/maintenance/cache-cleanup/tests` (in `lint.yml`) pins its selection, its permissions, the GHCR image cache of `docker-release` and that `resolve` / `prune-prerelease-tags` never read the `buildcache` tag.
- **`notify/cicd-failure`** — posts the failure to the n8n webhook. Context values and the secret go through `env:` and the JSON is built with `jq -n --arg` (MAIR-416: a forged branch name used to be able to inject shell code); keep it that way.
- **`security/semgrep`** (MAIR-230) — SAST with a Semgrep image pinned by **version + digest** (input `image`; the org's "major tag" pinning rule does not apply here, bump tag and digest together). Inputs: `config` (space/newline-separated rulesets, one `--config` each), `paths`, `exclude` (defaults to `cicd-repo`, which every workflow checks out inside the workspace), `fail_on_findings` (default `'true'`), `upload_sarif` (default `'false'`, needs `security-events: write`), `sarif_category`, `artifact_name` (`semgrep-sarif`). The scan step never fails by itself: it records the exit code, the SARIF is uploaded (artifact, optionally code scanning), then a last step applies the verdict (exit 1 → findings, fail or warn; any other non-zero → Semgrep error, always fails). Outputs `findings`, `exit_code`, `sarif_file`. Called by the `security_sast` job of **every** stack workflow through the `semgrep_config` / `semgrep_fail_on_findings` workflow inputs (per-stack defaults and the rollout are in `README.md`). Code-scanning upload stays off in the workflows: consumer callers declare top-level `permissions:` without `security-events`, and a nested job cannot request more than its caller grants (startup failure).
- **`release/declare-version`** (MAIR-1473): job `declare_dev_version` of the four service stacks, off while `versions_repository` is empty. One `repository_dispatch` `service-version` per image of `release-dev` to `mairie360/App_versions`, whose workflow validates the same payload (change both together) and commits `envs/dev/versions.yaml`. Token of the versions app, limited to that repository; any refusal fails the job. Tests: `actions/release/declare-version/tests` (in `lint.yml`).
- **`release/publish-openapi-rust`** — `cargo open_api > openapi.json` (or the `spec_file` input: release-dev passes the spec of the `build` job, MAIR-999) → `npx -y orval@<orval_version>` (pinned, 8.54.0) → publishes `@<org>/<package_name>-openapi` to `npm.pkg.github.com`. Since MAIR-815 the package embeds the exported spec unchanged (`@<org>/<x>-openapi/openapi.json`) and `contractHash` in its `package.json` (sha256 of the spec in canonical JSON + `FORMAT` + orval version + the repo's `orval.config.js`; `actions/lib/openapi_package.py`, `decide` then `publish`). With `skip_unchanged: 'true'` (release-dev, the promotion fallbacks) nothing is published when the package of `dist_tag` has the same hash: the dist-tag does not move and no consumer gets a bump. Outputs `published`, `version` (the version carrying the contract: the new one or the one kept), `contract_hash`. The pull request preview (`dist_tag: pr`) publishes at every head. Tests: `actions/lib/tests/test_openapi_package.py` (shared fake npm `actions/lib/tests/fake_npm.py`).
- **`release/promote-openapi`** (MAIR-999) — promote job of promote-staging / promote-prod (APIs, BFFs): `promote_openapi.py` packs the package of the previous environment (`from_version`), sets the new `version` and publishes it with the new dist-tag, so a promotion never compiles the API or reruns orval. MAIR-815: a commit whose contract did not change has no package of its own, its source is the newest published version of the same stage (`-dev.` / `-rc.`) at or below `from_version` carrying a `contractHash` (`reused_source`); nothing is republished when the package of the target dist-tag (`staging`, `latest`) has the same `contractHash` (outputs `republished: false`, `version` = the kept one). Output `published`: `false` only when the source version is missing (404), then the workflow falls back to `publish-openapi-*`; any other npm error fails; a target version already published is a no-op (rerun). Tarball members are checked (no path outside the extraction folder). Tests: `python3 -m unittest discover -s actions/release/promote-openapi/tests` (in `lint.yml`, fake `npm` + workflow wiring).
- **`release/publish-openapi-typescript`** — the same for the TS BFFs: generates the orval client (`endpoints/` and `model/`) from the contract the BFF exports (`spec_file`), adds that spec as `openapi.json`, then publishes `@<org>/<package_name>-openapi` to `npm.pkg.github.com` with `dist_tag` (`dev`, `staging`, or `latest`); same `contractHash` / `skip_unchanged` rule as the Rust action, same pinned orval.
- **`release/docker-manual-build`** (formerly `docker/docker_manual_build`) — manual/off-main image build escape hatch; refuses to run on `main`. Composite action taking `package_name` and `github_token`; the caller must pass the token explicitly (composites cannot read `secrets`).
- **Rust caches are written by `main` only** (MAIR-1002): every `Swatinem/rust-cache` step (the `apis` and `back-lib` actions) has `save-if: ${{ github.ref == 'refs/heads/main' }}`. A pull request restores the caches of `main` and writes none: its `refs/pull/<n>/merge` entries (100 to 700 MB per job) cannot be read by another run but count against the repository's 10 GB cache quota, and used to evict the `main` entries within minutes (Core_API stood at 9.87 GB, "No cache found" on nearly every run). New Rust job: copy that `with:`. Since MAIR-1413 the `apis` actions name their keys explicitly (`shared-key`), with the job ids they had before so main's existing entries keep serving: `lint`, `build` (each written by its own job: sharing them was measured, `cargo run` on clippy's check-mode artifacts compiled for 6 min instead of 22 s) and `unit_test`, the instrumented `target/llvm-cov-target` cache every crate job restores and only the root package's crate job writes (`save_cache` input). `dependencies/apis` has no cache (it compiles nothing; cargo-audit comes prebuilt from `taiki-e/install-action`). The `back-lib` actions keep one key per job (not measured).

## Per-stack workflow notes

Every stack workflow (`*cicd.yml` called with `workflow_call`) declares top-level `permissions: contents: read` (plus `packages: read`): a job without its own block (lint, build, tests running the pull request's code) never inherits the caller job's write scopes, and only the release jobs gated on `refs/heads/main` request `write` (`tests/pins/test_pins.py`).

| Workflow | Stack | Extra behavior |
|---|---|---|
| `APIs_cicd.yml` | Rust API | Check actions `*/apis` (`integration/apis` too). `cargo audit`, `cargo clippy -D warnings`, Semgrep + Gitleaks (`security_sast`, blocking by default since MAIR-416, `build` needs it); coverage via the downstream **`cargo cov` alias** (must run tests, enforce the threshold, and emit `codecov.json`) + Codecov upload (main / PR-to-main, `CODECOV_TOKEN` is a **required** secret); `unit_test` needs only `lint` and runs in parallel with `build` (so `release-dev` needs both); `build` only generates the OpenAPI spec (`openapi-spec` artifact, no release build since MAIR-999: the Dockerfile compiles the image), which `gdpr_contract` and the dev publication read; publishes OpenAPI (rust, `X.Y.Z-dev.N`, MAIR-1270). The integration (`./integration_test.sh`), ZAP and k6 stacks are staging gates of `promote-staging.yml` (MAIR-494): they log in to GHCR and export `IMAGE_REF=<image>@<dev digest>` so the compose stacks test the published image instead of rebuilding from `development.Dockerfile`; the ZAP and k6 jobs check out the full `cicd-repo/` for the OpenAPI coverage gate files. `pr_smoke` (MAIR-1440, opt-in input, `Integration smoke`): on same-repo, non-bot pull requests, runs the repo's `./integration_test.sh` with `SMOKE=1` and an empty `IMAGE_REF` (the script builds `development.Dockerfile` from the PR), through `integration/apis` with `smoke: 'true'`; the repo decides which newman folders its smoke plays, never the coverage request (`actions/integration/apis/tests`, in `lint.yml`). |
| `back-lib-cicd.yml` | Rust library | Check actions `*/back-lib` (`security/back-lib` = `security_audit`). `cargo audit` + `cargo deny check advisories licenses`, Semgrep (report-only by default), `cargo lint_check` (a cargo alias the repo must define), tests run once through the library's `cargo cov` alias (`cargo llvm-cov --fail-under-lines`, writes `codecov.json`, MAIR-467; MAIR-1441: the threshold is enforced, a library without a `cov` alias gets `--fail-under-lines <min_lines>`, default 80) + Codecov upload, `cargo publish` to crates.io, then lands the version bump on `main` through a `chore/release-bump-<version>` PR that GitHub's auto-merge squash-merges once the required checks pass, with a `[skip ci]` subject (`main` rejects direct pushes with `GH013`; the release app needs `contents` + `pull_requests` write; the calling repo must allow auto-merge and delete merged branches). The branch commit itself carries no `[skip ci]`: as the PR's head it kept the required checks from running, and the immediate merge was refused at every release |
| `BFFs-cicd.yml` | Node/TS BFF | Check actions `*/bffs` (`dependencies/bffs` with `audit: 'true'` = `security_audit`). `npm audit --omit=dev --audit-level=high` (blocking; the full audit is report-only), Semgrep via the `security/semgrep` action (`p/typescript`, `p/owasp-top-ten`, `p/nodejs`, `p/expressjs`, `p/secrets`, `p/dockerfile`, `p/github-actions`, blocking), Docker build with GH Packages `.npmrc` secret, publishes OpenAPI (typescript, from the committed `openapi_spec_path`). The integration (`./integration_test.sh`, MAIR-262), ZAP and k6 stacks on `<image>@<dev digest>` are staging gates of `promote-staging.yml` (MAIR-494): `integration/bffs` logs in to GHCR, writes the build `.npmrc`, runs the script with `IMAGE_REF` + `NODE_AUTH_TOKEN`, then (`if: always()`) summarizes `newman-reports/newman.xml` in the job summary (`newman_summary.py`, tested in `lint.yml`) and uploads the folder as the `newman-report-<package_name>` artifact; the ZAP / k6 jobs check out the full `cicd-repo/` for the OpenAPI coverage gate files; the workflow outputs `release_published` / `release_version` are gone. |
| `frontend-cicd.yml` | Next.js | Check actions `*/fronts` (`dependencies/fronts` with `audit: 'true'` = `security_audit`, `security/fronts` / `performance/fronts` take `target_image`). `npm audit --omit=dev --audit-level=high` (blocking, production dependencies only since MAIR-510; the full audit including dev dependencies runs report-only), Semgrep (blocking by default since MAIR-416), `npm run build` (the `build` job, off main only since MAIR-1009: on main `release-dev` needs lint / audit / SAST / test and the image build is the only build), `npm test` (mandatory, no `--if-present`), Docker image only (no npm publish), npm token as a BuildKit secret (`node_auth_token`). No ZAP or k6 job on pull requests (like the APIs and BFFs): the front's `./security_test.sh` (ZAP) and `./performance_test.sh` (k6) only run as staging gates of `promote-staging.yml` on the published image (`TARGET_IMAGE=<image>@<dev digest>`, MAIR-516, MAIR-494); they stay available locally. The Playwright journeys of the front's `e2e/` (`./e2e_test.sh`, `docker-compose-e2e.yml`) are the `e2e_tests` gate of `promote-staging.yml` on `TARGET_IMAGE=<image>@<dev digest>` (MAIR-1400: a failed journey blocks the staging promotion) and again the prod gate `e2e_tests` of `promote-prod.yml` on `TARGET_IMAGE=<image>@<staging digest>`, only when a version will be released (MAIR-602, action `e2e/fronts`: fails without specs or without a `results.json` holding a passed journey, summary + `e2e-report` artifact; `actions/e2e/fronts/tests` in `lint.yml`). Top-level `permissions: contents: read, packages: read` (MAIR-436): only the release jobs request write scopes, and the fronts grant `contents`/`packages`/`id-token: write` on their calling `CICD` job only (workflow default `contents: read`). |
| `front-libs-cicd.yml` | npm component library | Check actions `*/front-lib` (`security/front-lib` = `security`: npm audit + `typecheck`). The blocking `npm audit` covers production dependencies only (`--omit=dev`, #161: the `braces` advisory GHSA-vfj7-8cjw-p6xm has no fixed release and only reaches lint tooling); the full audit, development tools included, runs after it as a warning with the report in the job summary (`dependencies/front-lib` and `security/front-lib`). Semgrep (report-only by default; `storybook` and `package` need it). Publishes to GitHub Packages via manual git-tag bump (`vMAJOR.MINOR.PATCH`, rolls at 10), deploys Storybook to GitHub Pages when `src/` changed |
| `bffs-lib-cicd.yml` | npm library shared by the BFFs (`bffs_lib`, MAIR-234) | Check actions `*/bffs-lib`. `npm audit --omit=dev` (blocking; the full audit is report-only), `npm run lint`, Semgrep (report-only by default, `build` needs it), `npm run build` (tsc), `npm test` (the repo's jest config enforces its coverage thresholds) + Codecov upload (`coverage/lcov.info`, `CODECOV_TOKEN` required). On `main`, `package` runs `semantic-tag`, then sets the version in the workspace only and publishes `@mairie360/bffs-lib` to GitHub Packages when a release is published (no version commit back, like `front-libs`). No Storybook. |
| `database_cicd.yml` | DB + Liquibase | Check actions `unit-tests/db`, `performance/db`. Runs `./test.sh`, Semgrep (blocking by default since MAIR-416, `release-dev` needs it), builds two images (`<package_name>` and `liquibase-migrations` from `./liquibase/Dockerfile`) through `docker-release` (`extra_package_name`), so its mobile tags are `dev` / `staging` like the other stacks. `performance_tests` (MAIR-476) runs the repo's `./performance_test.sh` (schema bench with latency thresholds) on every event, PRs included, in parallel with the other jobs; `release-dev` does not need it, but promote-staging refuses a commit whose main run has a failed job. Skipped with a warning when the script is missing. `release_folder` (MAIR-491) is a job of `promote-prod.yml` (`stack: database`): the version `next-version` computed for the commit goes to the `release/release-folder` action, and a finding skips the prod release; `gdpr_inventory` (MAIR-285) is another database job of `promote-prod.yml` (see "GDPR inventory gate") |
| `main-gates.yml` | called by `APIs_cicd.yml` / `frontend-cicd.yml` | Opt-in gates of a `main` push, see "Release / promotion model" |
| `terraform_cicd.yml` | Terraform (`Infra`) | MAIR-617. Check action `unit-tests/terraform` per root of the `roots` JSON input (fmt, `init -backend=false`, validate, `terraform test` with mocked providers); `security_sast` = Semgrep (`p/secrets p/terraform p/github-actions` + GDPR, blocking) + Gitleaks + `security/terraform` (Trivy `config`, pinned image, blocking on HIGH/CRITICAL, `.trivyignore`). No release job and no cloud credential: Terraform is applied by hand. `N8N_WEBHOOK_SECRET` optional. |
| `cicd.yml` | **this repo** | semantic-release on push to `main` (angular preset, `feat`→minor / `fix`,`perf`→patch) |
| `auto-approve.yml` | every repo (`workflow_call`, `cicd_version` input) and this repo | approves a `renovate[bot]` PR only while Renovate alone wrote and pushed it: every commit authored by `renovate[bot]`, committed by `web-flow` / `renovate[bot]`, signature verified, and the event sender `renovate[bot]`, read at the event's head, which must still be the PR's head and the last commit (else the event is stale and approves nothing) (`actions/review/auto-approve/renovate_only.py`, tested in `lint.yml`); the approval names that revision (`commit_id`, REST API, no third-party action); on any other push or a check that did not answer it dismisses its approval (a stale event does neither: the later push decides; a reopen by someone else keeps an approval that already names the event head, since a reopen pushes nothing, and never posts a new one). `pull-requests: write` only, the PR's code never checked out. The callers' template is in the workflow's header |

## What downstream repos must provide

Since MAIR-998 the compose stacks name their upstreams `ghcr.io/mairie360/<name>:${UPSTREAM_TAG:-dev}` (nested inside an `${X_IMAGE:-…}` default is fine); `verify-pins` refuses hard-coded moving tags.

Depending on which workflow they call: a root `Dockerfile`; a `docker-compose.test.yml` exposing services named `security-scan` (ZAP), `k6-perf-test` or `db-test` (jobs use `--exit-code-from <that service>`); for `APIs_cicd.yml`, an `integration_test.sh` (same shape as `security_test.sh`) driving a `docker-compose-integration.yml` whose test-runner service exercises the API and sets the exit code; for `BFFs-cicd.yml` (MAIR-262), the same `integration_test.sh` + `docker-compose-integration.yml` with a `newman` service that replays the repo's collection against the BFF (`--bail`, its exit code is the script's) and writes the junit report to `newman-reports/newman.xml` (relative to the repo root; the script creates the folder); for `APIs_cicd.yml` and `BFFs-cicd.yml`, compose stacks whose service under test reads `${IMAGE_REF}` (no `build:` block), `*_test.sh` scripts that build a local image and export `IMAGE_REF` themselves when the variable is empty and clone `cicd-repo/` at the pinned `cicd_version` when it is absent, a ZAP service that mounts `cicd-repo/tests/zap/zap_hooks.py` and passes it with `--hook`, and a `load-test.js` built on `cicd-repo/tests/k6/coverage.js` with one handler per operation of `openapi.json`; for `frontend-cicd.yml` callers (checked by the `rgaa` job of `promote-prod.yml`, MAIR-317), a `rgaa.yaml`, an `accessibility_test.sh` and a `docker-compose-accessibility.yml` whose front reads `${IMAGE_REF}` and whose `a11y` runner service runs `cicd-repo/tests/a11y/run.sh`; for `front-libs-cicd.yml`, a `rgaa.yaml` of Storybook stories; `test.sh` (database); npm scripts `lint` / `build` / `test` / `typecheck` / `build-storybook`; cargo commands `cargo open_api` and the `cargo lint_check` alias (plus the `cargo cov` alias for `APIs_cicd.yml`, which must emit `codecov.json` and enforce the coverage threshold itself); an `openapi-spec.json` / `openapi.json` at repo root for OpenAPI publishing. Since MAIR-493 the check jobs that did not use this repo before (dependencies, lint, build, unit tests, the API integration job, the front ZAP / k6 jobs, the database tests and bench) hold a **sparse** `cicd-repo/` with `actions/` only: a script that needs `cicd-repo/tests/` there must test for the file, not the folder, and cannot `git clone` into the existing `cicd-repo/` (the full checkout, with `tests/`, is only in `security_sast` and the ZAP / k6 jobs of `APIs_cicd.yml` / `BFFs-cicd.yml`). Fronts promoted to prod also ship `./e2e_test.sh` and `e2e/*.spec.ts` (MAIR-603; `actions/e2e/fronts` fails without them), the script driving a `docker-compose-e2e.yml` stack whose `playwright` service writes `e2e-report/results.json`.

## Conventions

- Commit messages: Conventional Commits (angular) — `feat:`, `fix:`, `perf:`, `chore(deps):`, breaking via `!` or footer. This drives every semantic-release version bump.
- Pin third-party actions by full commit SHA with the ref in a comment on the same line (`actions/checkout@<40-hex> # v7`; `# stable` or `# cargo-llvm-cov` for an action that follows a branch or a tool): a moved tag cannot change what runs with the CI secrets, and Renovate's `pinDigest` writes and updates exactly this shape. `tests/pins/test_pins.py` (run by `lint.yml`) refuses any other third-party `uses:` in the workflows and composite actions. Local actions (`./`) and the org's own refs (`mairie360/CICD@vX.Y.Z`, kept on release tags and moved with `inputs.cicd_version`) are not third-party.
- Codecov uploads are **never blocking** (`fail_ci_if_error: false` everywhere, MAIR-467): Codecov only reports coverage, thresholds are enforced by the test commands (`cargo cov`, jest config). A Codecov outage (expired certificate on 2026-10-05) used to fail `unit_test` and skip every release.
- Every job that starts a Docker stack (`*_test.sh`, `test.sh`) is bounded (MAIR-468): job `timeout-minutes` (25 for APIs / fronts / database, 120 for the ZAP + k6 job of the APIs and BFFs (40 for the fronts), 40 for the BFF integration job) and, outside the BFFs, a 15 min step timeout followed by an `if: failure()` "Dump container logs" step. A stack that never gets ready (e.g. a `*-ready` service polling `/health` forever) used to hold a runner for GitHub's 6 h default and starve the whole org's queue.
- **Non-regression through the staging gates** (MAIR-262): a BFF whose newman collection fails (e.g. an upstream contract field renamed, a status code changed) makes the `integration_tests` job of `promote-staging.yml` fail, and `promote` (`!contains(needs.*.result, 'failure')`) is not run, exactly like a ZAP or k6 failure. The report stays readable in the job summary and the `newman-report-<package_name>` artifact.
- French is used in comments and step names throughout; `# [CHANGEMENT]` / `# [NOUVEAU]` mark deliberate deviations from a previous version — keep annotating significant changes the same way.

## Pull request reviewers

Every PR requests a review from the whole team, minus its author: `CarolinHugo`, `LAURETbenjamin`, `MathTek` and `Quentintnrl` (`gh pr create … --reviewer CarolinHugo,LAURETbenjamin,MathTek`). `.github/CODEOWNERS` makes GitHub request them automatically as well.
