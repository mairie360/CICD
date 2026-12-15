# `actions/promote/`

Actions of the promotion workflows `promote-staging.yml` / `promote-prod.yml` (MAIR-494, epic
MAIR-492). The gates between two environments go here too, one sub-folder per check and stack, like
the other types (`actions/<type>/<stack>`).

- `resolve/`: picks the promoted commit (`sha` input, else main's newest eligible one) and refuses
  it unless it is on the previous environment: its `X.Y.Z-dev.N` image released by a green main run
  for staging, its `X.Y.Z-rc.N` image for prod (MAIR-1270: found through the image's revision
  label, `actions/lib/`). Outputs the full sha, the image, the digest(s) the promotion must re-tag
  and the versions of the commit (`source_version`, `dev_version`, `rc_version`). Tests: `python3 -m unittest discover -s actions/promote/resolve/tests`.
- `verify-pins/` (MAIR-1005): step of promote-prod's `resolve` job; refuses the commit unless every
  `@mairie360/*` package of its `package.json` is an exact published version (release or dev / staging
  build) and every upstream `ghcr.io/mairie360/*` image of its test stacks (`docker-compose-*.yml`)
  uses `${UPSTREAM_TAG:-dev}` (MAIR-998) or an existing `X.Y.Z` tag. `mode: report` only warns. Tests:
  `python3 -m unittest discover -s actions/promote/verify-pins/tests`.
- `next-version/`: semantic-release dry run on a commit that may be behind main's tip (local bare
  mirror + `url.<mirror>.insteadOf`), for the version and notes promote-prod releases. Also outputs the dev version of the commit, `X.Y.Z-dev.N`
  (`dev_version`, `target_version`, `count`), which the `dev_version` job of the stack workflows
  computes once (MAIR-1270).
- `create-release/`: tags the promoted commit `v<version>` with `git push` and a token of the
  release app (`contents` + `workflows` write: GitHub refuses the ref to any token without
  `workflows` when the commit's workflows differ from main's), then creates the GitHub release on
  that tag (`--verify-tag`) with the run's token. Idempotent on a rerun. Tests:
  `python3 -m unittest discover -s actions/promote/create-release/tests`.
- `gdpr-inventory/` (MAIR-285, database): migrates an empty database with the staging images of
  the promoted commit and checks every column against the repo's `gdpr/inventory.yaml`
  (`tests/gdpr/check.mjs`); job `gdpr_inventory` of promote-prod. Tests: `cd tests/gdpr && npm test`.
- `gdpr-marker/` (MAIR-290, APIs / BFFs): plays the repo's `gdpr-marker.yaml` journey on the staging
  image and searches every container's logs for the marker user's values; job `gdpr_marker`.
- `gdpr-simulation/` (MAIR-497, APIs / BFFs): GDPR usage simulation on the staging image, then
  deterministic checks and an AI review (`tests/gdpr/simulation`); job `gdpr_simulation`.

The OpenAPI package of a promotion is republished from the previous environment by
`actions/release/promote-openapi` (MAIR-999), not regenerated: see that action.
