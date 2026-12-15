#!/bin/sh
# MAIR-1390: command run inside the pinned Playwright image (runner-image) by action.yml:
#   /engine  this folder (read-only)   /work  the caller's repository   /out  the results
# The engine is copied out of the read-only mount before `npm ci` (no root-owned node_modules on the host).
set -eu
[ -w "${HOME:-/nonexistent}" ] || export HOME=/tmp
mkdir -p /tmp/engine
tar -C /engine --exclude=./node_modules -cf - . | tar -C /tmp/engine -xf -
cd /tmp/engine
PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci --no-audit --no-fund --no-update-notifier --loglevel=error
exec node run.mjs --plan "/work/${DESIGN_MATCH_PLAN}" --out /out "$@"
