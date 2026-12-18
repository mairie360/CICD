#!/usr/bin/env bash
# Checks a bundle of document templates with `document-check` of a mairie360-api image (MAIR-1273):
# the very Typst version and data contracts of the API that will read it. Every template compiles
# with its example and with the data the API sends, the examples follow their schema, and every
# document of the API has a template. Previews (PDF) go to <previews dir>.
#
#   check.sh <bundle.tar.gz> <api image> <previews dir> [pass|fail]
#
# `fail` turns the check around (the CI self-test: a broken bundle must be refused).
set -euo pipefail

bundle="${1:?bundle}"
image="${2:?api image}"
previews="${3:?previews dir}"
expect="${4:-pass}"
case "$expect" in pass|fail) ;; *) echo "expect is pass or fail" >&2; exit 2 ;; esac

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cp "$bundle" "$work/bundle.tar.gz"
mkdir -p "$work/previews" "$previews"
# The image runs as uid 65532 (distroless nonroot): it reads the bundle and writes the previews.
chmod 0755 "$work"
chmod 0644 "$work/bundle.tar.gz"
chmod 0777 "$work/previews"

set +e
docker run --rm --network none --read-only \
  -v "$work:/work" --entrypoint /app/mairie360-api "$image" document-check \
  /work/bundle.tar.gz --out /work/previews | tee "$work/report.txt"
code="${PIPESTATUS[0]}"
set -e
cp -R "$work/previews/." "$previews/" 2>/dev/null || true
cp "$work/report.txt" "$previews/report.txt"

{
  echo "## Document templates check"
  echo
  echo "API image: \`$image\`"
  echo
  echo '```'
  cat "$work/report.txt"
  echo '```'
} >> "${GITHUB_STEP_SUMMARY:-/dev/null}"

if [ "$code" -eq 2 ]; then
  echo "::error::document-check could not read the bundle (exit 2)"
  exit 1
fi
# 0 = clean, 1 = refused: anything else means document-check did not run (an image without it,
# a crash), which must never count as the refusal the self-test expects.
if [ "$code" -ne 0 ] && [ "$code" -ne 1 ]; then
  echo "::error::document-check did not run (exit $code): does the image ship it?"
  exit 1
fi
if [ "$expect" = pass ] && [ "$code" -ne 0 ]; then
  echo "::error::the bundle is refused by the API (see the report above)"
  exit 1
fi
if [ "$expect" = fail ] && [ "$code" -eq 0 ]; then
  echo "::error::this bundle should have been refused"
  exit 1
fi
echo "document-check: exit $code, expected $expect"
