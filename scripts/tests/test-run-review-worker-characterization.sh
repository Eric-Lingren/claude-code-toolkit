#!/usr/bin/env bash
# Characterization tests for the review worker launch (review-watcher/run-review.sh)
# beyond test-run-review.sh: argument handling, PATH and env given to claude, the
# headless flags, stale-output clearing, request-id attachment and the blocked
# write verbs. claude is a fake binary; nothing real runs.
#
# Usage: bash test-run-review-worker-characterization.sh
# Exit 0 = all passed. Exit 1 = one or more failed.

set -uo pipefail

SCRIPTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SCRIPT="$SCRIPTS_DIR/review-watcher/run-review.sh"
EVENTS="$SCRIPTS_DIR/review-watcher/events.py"

PASS=0
FAIL=0
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

assert_pass() { echo "  PASS: $1"; PASS=$((PASS + 1)); }
assert_fail() { echo "  FAIL: $1"; FAIL=$((FAIL + 1)); }
assert_eq() { if [ "$1" = "$2" ]; then assert_pass "$3"; else assert_fail "$3 (expected '$2', got '$1')"; fi; }
assert_contains() { if printf '%s' "$1" | grep -qF -- "$2"; then assert_pass "$3"; else assert_fail "$3 ('$2' not in: $1)"; fi; }

FAKE_BIN="$TMP/bin"
mkdir -p "$FAKE_BIN"
cat > "$FAKE_BIN/claude" <<'FAKE'
#!/usr/bin/env bash
{
  printf 'ARGS:'; printf ' [%s]' "$@"; echo
  echo "PWD=$(pwd)"
  echo "PATH=$PATH"
  echo "REVIEW_WORKER=${REVIEW_WORKER:-}"
  echo "CLAUDE_CONFIG_DIR=${CLAUDE_CONFIG_DIR:-}"
} > "$FAKE_CLAUDE_REC"
case "${FAKE_CLAUDE_MODE:-ok}" in
  ok)
    echo '[]' > "$FAKE_RUN_DIR/findings.json"
    echo '# Summary' > "$FAKE_RUN_DIR/summary.md"
    echo '{"type":"result","session_id":"sess-9","permission_denials":[],"modelUsage":{"sonnet":{},"haiku":{}}}' ;;
  solo)
    # Outputs look fine but only the session model ran: the dimension agents were skipped.
    echo '[]' > "$FAKE_RUN_DIR/findings.json"
    echo '# Summary' > "$FAKE_RUN_DIR/summary.md"
    echo '{"type":"result","session_id":"sess-9","permission_denials":[],"modelUsage":{"sonnet":{}}}' ;;
  bad-findings)
    echo '[{"file":"a.py"}]' > "$FAKE_RUN_DIR/findings.json"
    echo '# Summary' > "$FAKE_RUN_DIR/summary.md"
    echo '{"type":"result","session_id":"sess-9","permission_denials":[]}' ;;
  no-session)
    echo '[]' > "$FAKE_RUN_DIR/findings.json"
    echo '# Summary' > "$FAKE_RUN_DIR/summary.md"
    echo '{"type":"result"}' ;;
  no-summary)
    echo '[]' > "$FAKE_RUN_DIR/findings.json"
    echo '{"type":"result","session_id":"sess-9","permission_denials":[]}' ;;
  garbage)
    echo 'not json'; exit 0 ;;
  crash)
    echo boom >&2; exit 3 ;;
esac
FAKE
chmod +x "$FAKE_BIN/claude"
export REVIEW_WATCHER_ALERTS="" FAKE_NODE_UNUSED=1

run_case() { # NAME MODE [extra run-review args...] -> RC, OUT, RUN_DIR, HOME_DIR, REC
  local name="$1" mode="$2"; shift 2
  RUN_DIR="$TMP/$name/run"; HOME_DIR="$TMP/$name/home"; REC="$TMP/$name/claude.rec"
  mkdir -p "$RUN_DIR" "$HOME_DIR" "$TMP/$name/cwd" "$TMP/$name/fnm/aliases/default/bin"
  OUT=$(cd "$TMP/$name/cwd" && FNM_DIR="$TMP/$name/fnm" REVIEW_WATCHER_HOME="$HOME_DIR" \
    REVIEW_WATCHER_CLAUDE_BIN="$FAKE_BIN/claude" FAKE_CLAUDE_MODE="$mode" \
    FAKE_CLAUDE_REC="$REC" FAKE_RUN_DIR="$RUN_DIR" \
    bash "$SCRIPT" --repo o/r --pr 7 --run-dir "$RUN_DIR" "$@" 2>&1)
  RC=$?
}
event_types() {
  REVIEW_WATCHER_HOME="$HOME_DIR" python3 - <<'PY'
import json, os
p = os.path.join(os.environ["REVIEW_WATCHER_HOME"], "events.jsonl")
try:
    print(" ".join(json.loads(l)["type"] for l in open(p) if l.strip()))
except FileNotFoundError:
    print("")
PY
}
seed_request() { # RID
  REVIEW_WATCHER_HOME="$HOME_DIR" python3 "$EVENTS" append request_seen --repo o/r --pr 7 --request-id "$1" >/dev/null
}

echo "== usage errors exit 2 before anything is written"
OUT=$(bash "$SCRIPT" --repo o/r --pr 7 --bogus x 2>&1); RC=$?
assert_eq "$RC" "2" "unknown flag exits 2"
assert_contains "$OUT" "unknown arg: --bogus" "unknown flag is named"
OUT=$(bash "$SCRIPT" --pr 7 --run-dir "$TMP/x" 2>&1); RC=$?
assert_eq "$RC" "2" "missing --repo exits 2"
assert_contains "$OUT" "usage: run-review.sh --repo ORG/REPO --pr N --run-dir DIR [--request-id ID]" "usage line printed"

echo "== claude is launched in the caller's cwd with headless flags"
run_case flags ok --request-id req-1
assert_eq "$RC" "0" "exits 0"
REC_TXT=$(cat "$REC")
assert_contains "$REC_TXT" "PWD=$TMP/flags/cwd" "claude cwd is the launch cwd"
assert_contains "$REC_TXT" "[--output-format] [json]" "json output format"
assert_contains "$REC_TXT" "[--add-dir] [$(cd "$RUN_DIR" && pwd)]" "run dir is added"
assert_contains "$REC_TXT" "[Write(/$(cd "$RUN_DIR" && pwd)/**)]" "write allowed only in the run dir"
assert_contains "$REC_TXT" "[/pr-code-review 7 --headless $(cd "$RUN_DIR" && pwd)" "prompt starts with the review command"
assert_contains "$REC_TXT" "Never post anything to GitHub." "prompt forbids posting"
for verb in "gh pr review" "gh pr comment" "gh pr merge" "gh pr edit" "gh pr close" "gh issue comment" "gh api" "git push"; do
  assert_contains "$REC_TXT" "[Bash($verb" "deny list has $verb"
done
assert_contains "$REC_TXT" "[Bash(*post-pr-review*)]" "deny list has post-pr-review"
assert_contains "$REC_TXT" "[Bash(git blame:*)]" "allowlist has git blame"

echo "== model and effort come from the pr-code-review tier"
read -r TIER_MODEL TIER_EFFORT <<<"$(python3 - "$SCRIPTS_DIR/../resources/model-tiers.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
t = d["tiers"][d["skills"].get("pr-code-review", d["default"])]
print(t["model"], t["effort"])
PY
)"
assert_contains "$REC_TXT" "[--model] [$TIER_MODEL] [--effort] [$TIER_EFFORT]" "tier model and effort passed"

echo "== node bin dir is put first on PATH"
assert_contains "$REC_TXT" "PATH=$TMP/flags/fnm/aliases/default/bin:" "fnm default bin leads PATH"
assert_contains "$REC_TXT" "REVIEW_WORKER=1" "worker flag is exported"

echo "== a missing node dir leaves PATH alone"
run_case nonode ok --request-id req-1
rm -rf "$TMP/nonode/fnm"
FNM_DIR="$TMP/nonode/fnm" REVIEW_WATCHER_HOME="$HOME_DIR" REVIEW_WATCHER_CLAUDE_BIN="$FAKE_BIN/claude" \
  FAKE_CLAUDE_REC="$REC" FAKE_RUN_DIR="$RUN_DIR" bash "$SCRIPT" --repo o/r --pr 7 --run-dir "$RUN_DIR" --request-id req-2 >/dev/null 2>&1
case "$(grep '^PATH=' "$REC")" in *"nonode/fnm"*) assert_fail "absent node dir must not be on PATH" ;; *) assert_pass "absent node dir not on PATH" ;; esac

echo "== stale outputs of an earlier attempt cannot pass the checks"
RUN_DIR="$TMP/stale/run"; mkdir -p "$RUN_DIR"
echo '[]' > "$RUN_DIR/findings.json"; echo '# old' > "$RUN_DIR/summary.md"; echo old-session > "$RUN_DIR/session_id"
run_case stale crash --request-id req-1
assert_eq "$RC" "1" "crash still fails"
RUN_DIR="$TMP/stale/run"
[ -e "$RUN_DIR/findings.json" ] && assert_fail "stale findings.json removed" || assert_pass "stale findings.json removed"
[ -e "$RUN_DIR/summary.md" ] && assert_fail "stale summary.md removed" || assert_pass "stale summary.md removed"

echo "== failure reasons"
run_case badfind bad-findings --request-id req-1
assert_eq "$RC" "1" "findings missing required keys fails"
assert_contains "$(cat "$HOME_DIR/events.jsonl")" "findings.json missing or invalid" "reason recorded"
run_case nosess no-session --request-id req-1
assert_contains "$(cat "$HOME_DIR/events.jsonl")" "no session_id in claude output" "missing session id reason"
run_case nosum no-summary --request-id req-1
assert_contains "$(cat "$HOME_DIR/events.jsonl")" "summary.md missing" "missing summary reason"
run_case solo solo --request-id req-1
assert_eq "$RC" "1" "run billed to one model fails"
assert_contains "$(cat "$HOME_DIR/events.jsonl")" "review skipped its dimension agents" "skipped agents reason"
case "$(event_types)" in *review_ready*) assert_fail "no review_ready when agents were skipped" ;; *) assert_pass "no review_ready when agents were skipped" ;; esac
run_case garb garbage --request-id req-1
assert_contains "$(cat "$HOME_DIR/events.jsonl")" "no session_id in claude output" "unparseable output reason"
run_case crash2 crash --request-id req-1
assert_contains "$(cat "$HOME_DIR/events.jsonl")" "claude exited 3" "exit code reason"
assert_contains "$OUT" "run-review: claude exited 3" "reason is echoed to stderr"
assert_eq "$(event_types)" "review_started failed" "started then failed"

echo "== missing claude binary reason"
RUN_DIR="$TMP/nobin/run"; HOME_DIR="$TMP/nobin/home"; mkdir -p "$HOME_DIR"
OUT=$(REVIEW_WATCHER_HOME="$HOME_DIR" REVIEW_WATCHER_CLAUDE_BIN="$TMP/missing" \
  bash "$SCRIPT" --repo o/r --pr 7 --run-dir "$RUN_DIR" --request-id req-1 2>&1); RC=$?
assert_eq "$RC" "1" "exits 1"
assert_contains "$(cat "$HOME_DIR/events.jsonl")" "claude binary not executable: $TMP/missing" "binary reason recorded"

echo "== without --request-id events attach to the latest request of the PR"
HOME_DIR="$TMP/attach/home"; mkdir -p "$HOME_DIR"
seed_request first; seed_request second
RUN_DIR="$TMP/attach/run"; REC="$TMP/attach/rec"
OUT=$(REVIEW_WATCHER_HOME="$HOME_DIR" REVIEW_WATCHER_CLAUDE_BIN="$FAKE_BIN/claude" \
  FAKE_CLAUDE_REC="$REC" FAKE_RUN_DIR="$RUN_DIR" bash "$SCRIPT" --repo o/r --pr 7 --run-dir "$RUN_DIR" 2>&1); RC=$?
assert_eq "$RC" "0" "exits 0"
IDS=$(python3 - "$HOME_DIR/events.jsonl" <<'PY'
import json, sys
print(" ".join(json.loads(l)["request_id"] for l in open(sys.argv[1]) if l.strip()))
PY
)
assert_eq "$IDS" "first second second second" "started and ready events carry the latest request id"

echo "== alerts script runs once after ready and after failure, output discarded"
printf 'import sys\nopen(sys.argv[0] + ".ran", "a").write(" ".join(sys.argv[1:]) + "\\n")\nprint("noise")\n' > "$TMP/alerts.py"
OUT=$(REVIEW_WATCHER_ALERTS="$TMP/alerts.py" REVIEW_WATCHER_HOME="$TMP/al/home" REVIEW_WATCHER_CLAUDE_BIN="$FAKE_BIN/claude" \
  FAKE_CLAUDE_REC="$TMP/al.rec" FAKE_RUN_DIR="$TMP/al/run" bash "$SCRIPT" --repo o/r --pr 7 --run-dir "$TMP/al/run" --request-id r 2>&1); RC=$?
assert_eq "$(cat "$TMP/alerts.py.ran")" "run" "alerts.py run invoked"
assert_eq "$OUT" "review ready: $(cd "$TMP/al/run" && pwd)" "only the ready line is printed"

echo
echo "Passed: $PASS  Failed: $FAIL"
[ "$FAIL" -eq 0 ]
