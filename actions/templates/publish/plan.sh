#!/usr/bin/env bash
# Decides what the dev publication of the templates repository does at this commit (MAIR-1274):
#   - a new release (NEW_RELEASE=true): bundle, check, tag, attach, publish, record;
#   - a release of this commit without published-dev.txt, left by a run that stopped after
#     creating it: resume it (has_asset tells whether its bundle is already attached);
#   - otherwise nothing.
# Writes publish, resume, version and has_asset to $GITHUB_OUTPUT. Needs gh (GH_TOKEN) and the
# checkout of the commit with its tags.
set -euo pipefail

out="${GITHUB_OUTPUT:-/dev/stdout}"
if [ "${NEW_RELEASE:-}" = true ]; then
  { echo "publish=true"; echo "resume=false"; echo "version=${NEW_VERSION:?}"; echo "has_asset=false"; } >> "$out"
  exit 0
fi

tag="$(git tag --points-at HEAD --list 'v*' | sort -V | tail -n 1)"
if [ -z "$tag" ]; then
  { echo "publish=false"; echo "resume=false"; } >> "$out"
  exit 0
fi
if ! assets="$(gh release view "$tag" --json assets --jq '.assets[].name')"; then
  echo "::error::$tag points at this commit but its release cannot be read"
  exit 1
fi
if grep -qx published-dev.txt <<<"$assets"; then
  echo "$tag is already published to dev"
  { echo "publish=false"; echo "resume=false"; } >> "$out"
  exit 0
fi
has_asset=false
grep -qx bundle.tar.gz <<<"$assets" && has_asset=true
echo "::notice::resuming the dev publication of $tag"
{ echo "publish=true"; echo "resume=true"; echo "version=${tag#v}"; echo "has_asset=$has_asset"; } >> "$out"
