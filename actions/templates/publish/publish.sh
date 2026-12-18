#!/usr/bin/env bash
# Publishes a checked bundle of document templates to the templates bucket of one environment
# (MAIR-1274), with the publication key of that bucket (mairie360/Infra `templates-publish-s3-key`):
# the exact archive the CI checked, never rebuilt. The bucket is versioned: the upload adds a
# version, then that very version is read back (not the newest one, which another run may have
# written meanwhile) and its sha256 compared with the expected one.
#
#   publish.sh <bundle.tar.gz> <expected sha256> <bucket> [object key]
#
# Needs AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY (the publication key) and S3_ENDPOINT /
# S3_REGION in the environment, and the aws CLI (preinstalled on the GitHub runners).
set -euo pipefail

bundle="${1:?bundle}"
expected="${2:?expected sha256}"
bucket="${3:?bucket}"
object="${4:-templates/bundle.tar.gz}"
: "${AWS_ACCESS_KEY_ID:?publication key missing}" "${AWS_SECRET_ACCESS_KEY:?publication key missing}"
endpoint="${S3_ENDPOINT:-https://s3.fr-par.scw.cloud}"
export AWS_DEFAULT_REGION="${S3_REGION:-fr-par}"

actual="$(sha256sum "$bundle" | cut -d' ' -f1)"
if [ "$actual" != "$expected" ]; then
  echo "::error::bundle sha256 $actual, expected $expected: not the archive the CI checked" >&2
  exit 1
fi

aws="aws --endpoint-url $endpoint"
version_id="$($aws s3api put-object --bucket "$bucket" --key "$object" --body "$bundle" \
  --content-type application/gzip --metadata "sha256=$expected" \
  --query VersionId --output text)"

# The CLI prints a missing value as `None`: an unversioned bucket gives no version to read back.
case "$version_id" in
  ""|None|null)
    echo "::error::$bucket gave no version id: the templates buckets are versioned (mairie360/Infra)" >&2
    exit 1 ;;
esac

readback="$(mktemp)"
trap 'rm -f "$readback"' EXIT
$aws s3api get-object --bucket "$bucket" --key "$object" --version-id "$version_id" "$readback" >/dev/null
if [ "$(sha256sum "$readback" | cut -d' ' -f1)" != "$expected" ]; then
  echo "::error::the object read back from $bucket differs from the published bundle" >&2
  exit 1
fi
echo "published s3://$bucket/$object version $version_id (sha256 $expected)"
echo "version_id=${version_id}" >> "${GITHUB_OUTPUT:-/dev/null}"
