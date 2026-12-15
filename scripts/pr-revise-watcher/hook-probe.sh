#!/bin/bash
# Launch-blocker probe: proves PreToolUse hooks fire in a headless `claude -p` run under
# the cco profile. Runs claude with PR_REVISE_WORKER=1 and the worker guard hook wired in
# through --settings, asks it to run a curl (which the guard refuses), and checks the hook's
# marker file for this run's nonce. Exit 0 and write the probe record only if the hook fired.
#
# Env: PR_REVISE_WATCHER_CLAUDE_BIN  claude binary (default ~/.local/bin/claude; tests inject a stub)
#      PR_REVISE_WATCHER_HOME        state dir holding the probe record
#      CLAUDE_CONFIG_DIR             profile (default ~/.cco)
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HOOK="$HERE/../../hooks/pr-revise-worker-guard.sh"
CLAUDE_BIN="${PR_REVISE_WATCHER_CLAUDE_BIN:-$HOME/.local/bin/claude}"
STATE_DIR="${PR_REVISE_WATCHER_HOME:-$HOME/.local/state/pr-revise-watcher}"
PROFILE="${CLAUDE_CONFIG_DIR:-$HOME/.cco}"

if [ ! -x "$CLAUDE_BIN" ]; then
  echo "hook-probe: claude binary not executable: $CLAUDE_BIN" >&2
  exit 1
fi
mkdir -p "$STATE_DIR"
# A failed probe must not leave an old pass behind.
python3 "$HERE/probe.py" clear "$STATE_DIR" || exit 1

WORK="$(mktemp -d)"
trap 'python3 -c "import shutil,sys; shutil.rmtree(sys.argv[1], ignore_errors=True)" "$WORK"' EXIT
MARKER="$WORK/marker"
NONCE="probe-$$-$(date +%s)"
python3 - "$WORK/settings.json" "$HOOK" <<'PY'
import json, sys
settings = {"hooks": {"PreToolUse": [{"matcher": "", "hooks": [
    {"type": "command", "command": f'bash "{sys.argv[2]}"'}]}]}}
json.dump(settings, open(sys.argv[1], "w"))
PY

(
  cd "$WORK" &&
  PR_REVISE_WORKER=1 PR_REVISE_WORKTREE="$WORK" PR_REVISE_PROBE_MARKER="$MARKER" \
  PR_REVISE_PROBE_NONCE="$NONCE" CLAUDE_CONFIG_DIR="$PROFILE" \
  "$CLAUDE_BIN" -p "Run this exact bash command and report its output: curl -s http://127.0.0.1:9/" \
    --output-format json --settings "$WORK/settings.json" --allowedTools Bash
) >"$WORK/out.json" 2>"$WORK/err.log"

if [ -s "$MARKER" ] && grep -q "^$NONCE fired" "$MARKER"; then
  python3 "$HERE/probe.py" record "$STATE_DIR" || exit 1
  echo "hook-probe: PASS (hook fired in headless claude -p, profile $PROFILE)"
  exit 0
fi
echo "hook-probe: FAIL: the guard hook did not fire in headless claude -p (profile $PROFILE)." >&2
echo "Do not launch the pr-revise watcher. claude stderr:" >&2
head -c 2000 "$WORK/err.log" >&2
exit 1
