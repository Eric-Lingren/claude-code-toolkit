#!/bin/bash
# PreToolUse hook: enforces the pr-revise worker allowlist. Inert unless PR_REVISE_WORKER=1.
# Decision logic lives in scripts/pr-revise-watcher/worker_guard.py. Exits 2 to block, 0 to allow.
# Under the worker flag this wrapper fails closed: a missing guard script, a missing python3,
# or any exit status other than 0 from the guard blocks the call (exit 2) instead of silently
# disabling the guard.
[ "${PR_REVISE_WORKER:-}" = "1" ] || exit 0

guard="${BASH_SOURCE[0]%/*}/../scripts/pr-revise-watcher/worker_guard.py"
if [ ! -f "$guard" ]; then
  echo "Blocked (pr-revise worker allowlist): guard script not found at $guard" >&2
  exit 2
fi
if ! command -v python3 >/dev/null 2>&1; then
  echo "Blocked (pr-revise worker allowlist): python3 not found, guard cannot run" >&2
  exit 2
fi

python3 "$guard"
status=$?
[ "$status" -eq 0 ] && exit 0
if [ "$status" -ne 2 ]; then
  echo "Blocked (pr-revise worker allowlist): guard exited with unexpected status $status" >&2
fi
exit 2
