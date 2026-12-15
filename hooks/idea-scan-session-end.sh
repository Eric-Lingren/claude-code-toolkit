#!/bin/bash
# SessionEnd hook: spawn the idea-scan agent in the background for plain
# sessions. Reads the hook JSON on stdin. Never blocks, always exits 0.
# Injectable spawn: IDEA_SCAN_SPAWN_CMD (run via bash -c) replaces the real
# `claude -p --agent idea-scan`. Tests set it to a stub and set
# IDEA_SCAN_SYNC=1 to wait for it. The command receives env:
# IDEA_SCAN_TRANSCRIPT, IDEA_SCAN_SESSION, IDEA_SCAN_CWD,
# IDEA_SCAN_PROMPT. IDEA_SCAN_DISABLE=1 turns the hook off.
# The agent runs with IDEA_SCAN_ACTIVE=1 so its own SessionEnd does not
# spawn another idea-scan run.
[ -n "${IDEA_SCAN_DISABLE:-}" ] && exit 0
[ -n "${IDEA_SCAN_ACTIVE:-}" ] && exit 0

INPUT=$(cat)
field() { echo "$INPUT" | jq -r --arg k "$1" '.[$k] // ""' 2>/dev/null; }
export IDEA_SCAN_TRANSCRIPT="$(field transcript_path)"
export IDEA_SCAN_SESSION="$(field session_id)"
export IDEA_SCAN_CWD="$(field cwd)"
[ -n "$IDEA_SCAN_TRANSCRIPT" ] || exit 0
export IDEA_SCAN_PROMPT="Run idea-scan. transcript_path: $IDEA_SCAN_TRANSCRIPT; session: $IDEA_SCAN_SESSION; cwd: ${IDEA_SCAN_CWD:-unknown}"
export IDEA_SCAN_ACTIVE=1

CMD="${IDEA_SCAN_SPAWN_CMD:-claude -p --agent idea-scan --permission-mode acceptEdits \"\$IDEA_SCAN_PROMPT\"}"
LOG="${IDEA_SCAN_LOG:-/dev/null}"
cd "${IDEA_SCAN_CWD:-.}" 2>/dev/null || true

if [ -n "${IDEA_SCAN_SYNC:-}" ]; then
  bash -c "$CMD" >>"$LOG" 2>&1 </dev/null
else
  nohup bash -c "$CMD" >>"$LOG" 2>&1 </dev/null &
  disown 2>/dev/null
fi
exit 0
