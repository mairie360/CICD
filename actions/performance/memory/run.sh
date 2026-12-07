#!/usr/bin/env bash
# Runs the consumer's performance_test.sh with the memory sampler of MAIR-1340 beside it, then
# reports the peaks. Usage: run.sh <target image or ""> <budget MiB> <command...>
set -uo pipefail
target="$1"; budget="$2"; shift 2
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
state="${RUNNER_TEMP:-/tmp}/k6-memory-$$.json"

python3 "$here/memory_watch.py" sample --state "$state" --target "$target" --budget-mib "$budget" &
watcher=$!

"$@"
status=$?

kill -TERM "$watcher" 2>/dev/null
wait "$watcher" 2>/dev/null

if ! python3 "$here/memory_watch.py" report --state "$state" --target "$target" \
  --budget-mib "$budget" --summary "${GITHUB_STEP_SUMMARY:-}"; then
  [ "$status" -eq 0 ] && status=1
fi
rm -f "$state"
exit "$status"
