#!/usr/bin/env bash
# Builds the bundle of document templates (MAIR-1273, epic MAIR-1263) from a checkout of
# mairie360/Templates: one gzipped tar holding manifest.json, templates/, fonts/ and assets/,
# the format mairie360-api reads (crates/documents, bundle format 1).
#
#   bundle.sh <source dir> <output dir> <version> [commit]
#
# The archive is reproducible: same files, same version, same commit => same bytes (sorted
# entries, fixed owner and dates, no gzip timestamp). Hidden files and anything outside the three
# folders are left out. Writes <output dir>/bundle.tar.gz and <output dir>/bundle.tar.gz.sha256.
set -euo pipefail

src="${1:?source directory}"
out="${2:?output directory}"
version="${3:?version}"
commit="${4:-}"

[ -d "$src/templates" ] || { echo "no templates/ folder in $src" >&2; exit 1; }
case "$version" in
  *[!A-Za-z0-9.+-]*|"") echo "invalid version '$version'" >&2; exit 1 ;;
esac
case "$commit" in
  *[!0-9a-f]*) echo "invalid commit '$commit'" >&2; exit 1 ;;
esac

stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/content" "$out"
for dir in templates fonts assets; do
  [ -d "$src/$dir" ] || continue
  # Regular files only, no hidden file or folder, no link (the API refuses them).
  (cd "$src" && find "$dir" -type f ! -path '*/.*' -print0) |
    while IFS= read -r -d '' file; do
      mkdir -p "$stage/content/$(dirname "$file")"
      cp "$src/$file" "$stage/content/$file"
    done
done
if [ -n "$commit" ]; then commit_json="\"$commit\""; else commit_json=null; fi
printf '{"format": 1, "version": "%s", "commit": %s}\n' "$version" "$commit_json" > "$stage/content/manifest.json"

(cd "$stage/content" && find . -type f | LC_ALL=C sort | sed 's#^\./##') > "$stage/files"
tar --create --file - --directory "$stage/content" --files-from "$stage/files" \
  --owner=0 --group=0 --numeric-owner --mode='u=rw,go=r' --mtime='@0' --format=gnu |
  gzip -n -9 > "$out/bundle.tar.gz"
(cd "$out" && sha256sum bundle.tar.gz > bundle.tar.gz.sha256)
echo "bundle $version: $(wc -l < "$stage/files") files, sha256 $(cut -d' ' -f1 "$out/bundle.tar.gz.sha256")"
