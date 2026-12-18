#!/usr/bin/env bash
# Attaches the checked bundle to the GitHub release of a version (MAIR-1274): only the files the
# release lacks, never over an existing one. `gh release upload --clobber` deletes the asset
# before replacing it, and a failed upload would lose the archive a rerun compares with; a release
# stopped between the two uploads gets the checksum alone.
#
#   attach.sh <version X.Y.Z> <directory holding bundle.tar.gz and bundle.tar.gz.sha256>
#
# Needs gh (GH_TOKEN).
set -euo pipefail

version="${1:?version}"
dir="${2:?directory}"

have="$(gh release view "v$version" --json assets --jq '.assets[].name')"
for file in bundle.tar.gz bundle.tar.gz.sha256; do
  if grep -qx "$file" <<<"$have"; then
    echo "$file is already attached"
  else
    gh release upload "v$version" "$dir/$file"
  fi
done
