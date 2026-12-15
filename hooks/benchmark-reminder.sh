#!/bin/bash
# SessionStart hook: nudge while a merged learning PR into a scorable skill has no benchmark score yet.
# Prints one line while any exist and nothing once each is scored. Never blocks (always exits 0), silent on any error.
# Local files only (the benchmark state file and the repo's change records): no network, no model, never scores anything.
# State dir follows LANE_STATE_DIR / LEARNINGS_LANE_HOME (read by the lane config).
# Shell short-circuit: after a clean run with nothing to report, Python writes a stamp file in the state dir. While the
# stamp is newer than the change records (and their folder), the benchmark file and the lane code, skip Python.
HERE="$(cd "$(dirname "$0")" 2>/dev/null && pwd -P)" || exit 0
LANE="$HERE/../scripts/learnings-lane"
REPO="$HERE/../.."

[ -f "$LANE/lane_status.py" ] || exit 0

# Source of truth: DEFAULT_STATE_DIR in scripts/learnings-lane/config.py. The fallback below is a copy kept so the shell
# short-circuit never starts Python; tests/test_lane_state_dir.py fails if the two drift apart.
STATE="${LANE_STATE_DIR:-${LEARNINGS_LANE_HOME:-$HOME/.local/state/learnings}}"
case "$STATE" in "~"/*) STATE="$HOME/${STATE#\~/}" ;; esac
STAMP="$STATE/benchmark-reminder.ok"
RECORDS="$REPO/attribution/change-records"
if [ -f "$STAMP" ] && [ -d "$RECORDS" ]; then
  NEWER="$(find "$RECORDS" "$STATE/benchmarks.json" "$STATE/eval-eligibility.json" "$STATE/compaction-proposals.json" "$LANE" -maxdepth 1 \( -type d -o -name 'chg-*.json' -o -name 'benchmarks.json' -o -name 'eval-eligibility.json' -o -name 'compaction-proposals.json' -o -name '*.py' \) -newer "$STAMP" -print -quit 2>/dev/null)"
  [ -z "$NEWER" ] && exit 0
fi
python3 "$LANE/lane_status.py" --session-line --quiet-stamp "$STAMP" --repo "$REPO" 2>/dev/null
exit 0
