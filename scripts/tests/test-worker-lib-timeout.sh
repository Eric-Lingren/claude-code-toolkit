#!/usr/bin/env bash
# worker_run_claude timeout wrapper: uses timeout, else gtimeout, else warns and runs
# unwrapped (the supervisor's limit still applies). The shell limit is TIMEOUT_MIN plus a
# grace so the supervisor's timeout event and retry always fire first.
#
# Usage: bash test-worker-lib-timeout.sh
set -uo pipefail
SCRIPTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
LIB="$SCRIPTS_DIR/watcher-core/worker-lib.sh"
PASS=0; FAIL=0
TMP=$(mktemp -d); trap 'rm -fr "$TMP"' EXIT
assert_eq() { if [ "$1" = "$2" ]; then echo "  PASS: $3"; PASS=$((PASS+1)); else echo "  FAIL: $3 (expected '$2', got '$1')"; FAIL=$((FAIL+1)); fi; }
assert_contains() { if printf '%s' "$1" | grep -qF -- "$2"; then echo "  PASS: $3"; PASS=$((PASS+1)); else echo "  FAIL: $3 ('$2' not in: $1)"; FAIL=$((FAIL+1)); fi; }

# Minimal PATH: only the tools the lib needs, so the host's timeout is not visible.
mkdir -p "$TMP/base"
for t in bash env cat; do ln -s "$(command -v $t)" "$TMP/base/$t"; done
cat > "$TMP/claude" <<'S'
#!/bin/bash
echo "claude-ran"
S
chmod +x "$TMP/claude"
stub() { # DIR NAME
  mkdir -p "$1"
  printf '#!/bin/bash\necho "%s $1" >> "$STUB_REC"\nshift\nexec "$@"\n' "$2" > "$1/$2"
  chmod +x "$1/$2"
}
stub "$TMP/with-timeout" timeout
stub "$TMP/with-gtimeout" gtimeout

run_case() { # NAME PATH-PREFIX -> ERR (stderr + result), REC (stub calls)
  local d="$TMP/$1"; mkdir -p "$d"
  STUB_REC="$d/rec"; : > "$STUB_REC"
  ERR=$( STUB_REC="$STUB_REC" PATH="$2$TMP/base" bash -c '
    WORKER_NAME=w TIMEOUT_MIN=30 RUN_DIR="$1" LAUNCH_CWD="$1" CLAUDE_BIN="$2"
    WORKER_ENV_FLAG=X CLAUDE_CONFIG_DIR_VAL=/tmp ALLOWED=(a) DENIED=(b)
    source "$3"; worker_run_claude hi; echo "RC=$RC" >&2; cat "$RESULT" "$STDERR" >&2
  ' _ "$d" "$TMP/claude" "$LIB" 2>&1 >/dev/null )
  REC=$(cat "$STUB_REC")
}

echo "== timeout present"
run_case a "$TMP/with-timeout:"
assert_contains "$REC" "timeout" "timeout is used"
assert_contains "$REC" "32m" "limit is supervisor limit plus grace"
assert_contains "$ERR" "claude-ran" "claude still ran"

echo "== gtimeout only"
run_case b "$TMP/with-gtimeout:"
assert_contains "$REC" "gtimeout" "gtimeout is used"
assert_contains "$REC" "32m" "gtimeout limit has grace"

echo "== neither"
run_case c ""
assert_eq "$REC" "" "no wrapper ran"
assert_contains "$ERR" "neither timeout nor gtimeout" "warns instead of failing"
assert_contains "$ERR" "RC=0" "still runs claude, exit 0"
assert_contains "$ERR" "claude-ran" "claude ran unwrapped"

echo "Passed: $PASS Failed: $FAIL"
[ "$FAIL" -eq 0 ]
