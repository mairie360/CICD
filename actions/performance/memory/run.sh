#!/usr/bin/env bash
# Runs the consumer's performance_test.sh with the memory sampler beside it, then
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
# The sampler exits 0 on its TERM (143 when the TERM came before Python installed its handler,
# a load test shorter than the interpreter's start): any other status means it crashed and the
# memory data is partial.
wait "$watcher"
sampler=$?
if [ "$sampler" -ne 0 ] && [ "$sampler" -ne 143 ]; then
  echo "::error title=Memory sampler::memory_watch.py sample exited with status $sampler" >&2
  [ "$status" -eq 0 ] && status=1
fi

if ! python3 "$here/memory_watch.py" report --state "$state" --target "$target" \
  --budget-mib "$budget" --summary "${GITHUB_STEP_SUMMARY:-}"; then
  [ "$status" -eq 0 ] && status=1
fi
rm -f "$state"
exit "$status"
