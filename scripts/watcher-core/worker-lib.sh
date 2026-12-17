#!/usr/bin/env bash
# Shared shell side of a headless watcher worker. Source it; it defines functions only.
#
# A worker runs one request: it appends events, launches `claude -p` headless under a
# read-only tool allowlist, then runs the alerts step so a banner fires as soon as the
# run ends. What it asks claude, which tools it allows and what counts as a finished
# run are each watcher's own; this is the part every worker shares.
#
# The caller sets, before calling worker_parse_args and worker_setup:
#   WORKER_PROG         script name shown in the usage line (e.g. run-worker.sh)
#   WORKER_NAME         prefix of failure messages on stderr (e.g. run-worker)
#   WORKER_CONFIG       the watcher's config.py (must answer `show KEY`)
#   WORKER_EVENTS       the watcher's events.py (must answer `append TYPE ...`)
#   WORKER_ALERTS       alerts script run as `<script> run`; empty skips the step
#   WORKER_ENV_FLAG     env var exported as 1 inside the claude session (a guard other
#                       tools check to refuse writes while a worker runs them)
#   WORKER_TIMEOUT_KEY  config key holding the run timeout in minutes
#   WORKER_DENIED_EVENT event type appended once per permission denial
# and, before worker_run_claude, the arrays ALLOWED and DENIED (tool allow/deny lists).
# Optional: WORKER_MODEL and WORKER_EFFORT, passed as --model and --effort when set.
#
# Functions
#   worker_parse_args "$@"     REPO PR RUN_DIR REQUEST_ID; exit 2 on bad usage
#   worker_setup               absolute RUN_DIR, CLAUDE_BIN, CLAUDE_CONFIG_DIR_VAL, node on
#                              PATH, TIMEOUT_MIN, RID_ARGS
#   worker_event TYPE [args]   append an event for REPO/PR/REQUEST_ID
#   worker_fail MESSAGE        message to stderr, `failed --reason`, alerts, exit 1
#   worker_run_alerts          run the alerts step; never changes the exit code
#   worker_clear_outputs FILE  remove outputs of an earlier attempt from RUN_DIR
#   worker_run_claude PROMPT   run claude in LAUNCH_CWD; sets RC, RESULT, STDERR. Shell timeout
#                              is TIMEOUT_MIN + WORKER_TIMEOUT_GRACE_MIN (default 2) as a backstop
#   worker_collect_result      SESSION_ID, DENIED_NAMES, HINT; appends the denial events
#                              and writes RUN_DIR/session_id
#
# The caller owns `set -uo pipefail` and sets LAUNCH_CWD="$(pwd)" first thing.

WORKER_CORE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

worker_parse_args() {
  REPO="" PR="" RUN_DIR="" REQUEST_ID=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --repo) REPO="$2"; shift 2 ;;
      --pr) PR="$2"; shift 2 ;;
      --run-dir) RUN_DIR="$2"; shift 2 ;;
      --request-id) REQUEST_ID="$2"; shift 2 ;;
      *) echo "unknown arg: $1" >&2; exit 2 ;;
    esac
  done
  if [ -z "$REPO" ] || [ -z "$PR" ] || [ -z "$RUN_DIR" ]; then
    echo "usage: $WORKER_PROG --repo ORG/REPO --pr N --run-dir DIR [--request-id ID]" >&2
    exit 2
  fi
}

worker_cfg() { python3 "$WORKER_CONFIG" show "$1" | python3 -c 'import json,sys;print(json.load(sys.stdin))'; }

worker_setup() {
  mkdir -p "$RUN_DIR"
  RUN_DIR="$(cd "$RUN_DIR" && pwd)"
  CLAUDE_BIN="$(worker_cfg CLAUDE_BIN)"
  CLAUDE_CONFIG_DIR_VAL="$(worker_cfg CLAUDE_CONFIG_DIR)"
  NODE_BIN_DIR="$(worker_cfg NODE_BIN_DIR)"
  # launchd has no fnm setup: without node on PATH every node-based hook fails.
  [ -d "$NODE_BIN_DIR" ] && export PATH="$NODE_BIN_DIR:$PATH"
  TIMEOUT_MIN="$(worker_cfg "$WORKER_TIMEOUT_KEY")"
  RID_ARGS=()
  [ -n "$REQUEST_ID" ] && RID_ARGS=(--request-id "$REQUEST_ID")
}

worker_event() { # TYPE [extra args...]
  local t="$1"; shift
  python3 "$WORKER_EVENTS" append "$t" --repo "$REPO" --pr "$PR" ${RID_ARGS[@]+"${RID_ARGS[@]}"} "$@" >/dev/null
}

# Banners now. A dead cmux socket or missing alerter must not change the exit code.
worker_run_alerts() {
  [ -n "$WORKER_ALERTS" ] && python3 "$WORKER_ALERTS" run >/dev/null 2>&1 || true
}

worker_fail() {
  echo "$WORKER_NAME: $1" >&2
  worker_event failed --reason "$1"
  worker_run_alerts
  exit 1
}

worker_clear_outputs() { # FILE... (a stale file must not pass the finished-run checks)
  local n
  for n in "$@"; do rm -f "$RUN_DIR/$n"; done
}

worker_run_claude() { # PROMPT
  local prompt="$1"
  RESULT="$RUN_DIR/claude-result.json"
  STDERR="$RUN_DIR/claude-stderr.log"
  # The supervisor (run_supervision) kills a run at TIMEOUT_MIN and owns the timeout event
  # and its one retry. This shell limit is only a backstop for a worker that outlives its
  # supervisor, so it is set WORKER_TIMEOUT_GRACE_MIN longer: the supervisor always fires
  # first and an exit 124 here never races it into logging a plain failure.
  local timeout_cmd=() no_wrapper= limit=$(( TIMEOUT_MIN + ${WORKER_TIMEOUT_GRACE_MIN:-2} ))
  if command -v timeout >/dev/null 2>&1; then timeout_cmd=(timeout "${limit}m")
  elif command -v gtimeout >/dev/null 2>&1; then timeout_cmd=(gtimeout "${limit}m")
  else no_wrapper=1; fi
  local tier_args=()
  [ -n "${WORKER_MODEL:-}" ] && tier_args+=(--model "$WORKER_MODEL")
  [ -n "${WORKER_EFFORT:-}" ] && tier_args+=(--effort "$WORKER_EFFORT")
  (
    # Lands in claude-stderr.log, not the worker's own stderr, so every run stays quiet.
    [ -n "${no_wrapper:-}" ] && echo "$WORKER_NAME: warning: neither timeout nor gtimeout found; relying on the supervisor's ${TIMEOUT_MIN}m limit" >&2
    cd "$LAUNCH_CWD" &&
    export "$WORKER_ENV_FLAG=1" CLAUDE_CONFIG_DIR="$CLAUDE_CONFIG_DIR_VAL" &&
      ${timeout_cmd[@]+"${timeout_cmd[@]}"} "$CLAUDE_BIN" -p "$prompt" \
      --output-format json \
      ${tier_args[@]+"${tier_args[@]}"} \
      --allowedTools "${ALLOWED[@]}" \
      --disallowedTools "${DENIED[@]}" \
      --add-dir "$RUN_DIR"
  ) >"$RESULT" 2>"$STDERR"
  RC=$?
}

# Session id (line 1) and denied tools (one per line after), whatever the exit code.
worker_collect_result() {
  local parsed denials tool
  parsed="$(python3 "$WORKER_CORE_DIR/parse-claude-result.py" "$RESULT")"
  SESSION_ID="$(printf '%s\n' "$parsed" | head -n1)"
  denials="$(printf '%s\n' "$parsed" | tail -n +2)"
  DENIED_NAMES=""
  if [ -n "$denials" ]; then
    while IFS= read -r tool; do
      [ -z "$tool" ] && continue
      worker_event "$WORKER_DENIED_EVENT" --tool "$tool"
      DENIED_NAMES="${DENIED_NAMES:+$DENIED_NAMES, }$tool"
    done <<<"$denials"
  fi
  [ -n "$SESSION_ID" ] && printf '%s\n' "$SESSION_ID" >"$RUN_DIR/session_id"
  HINT=""
  [ -n "$DENIED_NAMES" ] && HINT=" (denied tools, add to allowlist if needed: $DENIED_NAMES)"
  return 0
}
