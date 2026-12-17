#!/usr/bin/env bash
# Headless review worker: runs /pr-code-review for one PR and stops before posting.
#
# Usage: run-review.sh --repo ORG/REPO --pr N --run-dir DIR [--request-id ID]
#
# Appends review_started, launches `claude -p` headless with REVIEW_WORKER=1 and a
# read-only tool allowlist, then appends review_ready (findings.json, summary.md and
# session_id all present, and modelUsage shows the dimension agents ran) or failed.
# Model and effort come from the pr-code-review tier in resources/model-tiers.json. Every permission denial reported by claude is
# appended as a tool_denied event, so a failed run names the tool to add to the
# allowlist. Nothing here posts to GitHub; post-pr-review.py also refuses under
# REVIEW_WORKER=1. Binary, config dir and timeout come from config.py.
#
# The shared worker plumbing (argument parsing, events, the alerts step, the headless
# claude launch) lives in ../watcher-core/worker-lib.sh. This file keeps what is
# specific to a review: the allowlist, the prompt and the ready check.
#
# The claude session runs in the cwd run-review.sh was launched from (the watcher
# passes a detached worktree of the PR). review_ready records run_dir, session_id
# and cwd so /reviews can resume the session from that cwd.
#
# Either way it then runs the alerts step (alerts.py run), so the ready or failure
# banner fires as soon as the run ends, not on the next watcher tick.
# REVIEW_WATCHER_ALERTS swaps alerts.py; set but empty skips the step (tests).
#
# Exit 0 = review ready. Exit 1 = failed. Exit 2 = bad usage.

set -uo pipefail

LAUNCH_CWD="$(pwd)"  # the review runs here (the watcher passes the PR worktree)
HERE="$(cd "$(dirname "$0")" && pwd)"
WORKER_PROG="run-review.sh"
WORKER_NAME="run-review"
WORKER_CONFIG="$HERE/config.py"
WORKER_EVENTS="$HERE/events.py"
WORKER_ALERTS="${REVIEW_WATCHER_ALERTS-$HERE/alerts.py}"
WORKER_ENV_FLAG="REVIEW_WORKER"
WORKER_TIMEOUT_KEY="REVIEW_TIMEOUT_MINUTES"
WORKER_DENIED_EVENT="tool_denied"
# shellcheck source=../watcher-core/worker-lib.sh
. "$HERE/../watcher-core/worker-lib.sh"

worker_parse_args "$@"
worker_setup

worker_event review_started

if [ ! -x "$CLAUDE_BIN" ]; then
  worker_fail "claude binary not executable: $CLAUDE_BIN"
fi

# Run at the skill's tier from model-tiers.json, the same model and effort an interactive run gets.
TIER_FLAGS=$(python3 - "$HERE/../../resources/model-tiers.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
t = d["tiers"][d["skills"].get("pr-code-review", d["default"])]
print(t["model"], t["effort"])
PY
) || worker_fail "cannot read the pr-code-review tier from model-tiers.json"
read -r WORKER_MODEL WORKER_EFFORT <<<"$TIER_FLAGS"

# Read-only allowlist. Write is scoped to the run directory (// = absolute path).
ALLOWED=(
  "Read" "Grep" "Glob" "Agent"
  "Bash(gh pr view:*)" "Bash(gh pr diff:*)" "Bash(gh pr list:*)"
  "Bash(gh pr checks:*)" "Bash(gh repo view:*)" "Bash(gh issue view:*)"
  "Bash(git diff:*)" "Bash(git log:*)" "Bash(git show:*)" "Bash(git fetch:*)"
  "Bash(git status:*)" "Bash(git branch:*)" "Bash(git merge-base:*)"
  "Bash(git rev-parse:*)" "Bash(git ls-files:*)" "Bash(git blame:*)"
  "Write(/${RUN_DIR}/**)"
)
# Belt and braces: deny wins over allow, so write verbs stay blocked.
DENIED=(
  "Bash(gh pr review:*)" "Bash(gh pr comment:*)" "Bash(gh pr merge:*)"
  "Bash(gh pr edit:*)" "Bash(gh pr close:*)" "Bash(gh issue comment:*)"
  "Bash(gh api:*)" "Bash(git push:*)" "Bash(*post-pr-review*)"
  # Whole-disk scans walk into other apps' containers and fire the macOS app-data prompt.
  "Bash(find /)" "Bash(find / *)" "Bash(find ~)" "Bash(find ~ *)" "Bash(find ~/ *)"
  "Bash(find \$HOME *)" "Bash(find /Users *)" "Bash(find /Users/ *)"
  "Bash(find $HOME *)" "Bash(find $HOME/ *)" "Bash(find $HOME/Library*)"
)

# The run worktree has no node_modules; point dependency lookups at the main checkout.
MAIN_CHECKOUT=$(git -C "$LAUNCH_CWD" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) && MAIN_CHECKOUT=$(dirname "$MAIN_CHECKOUT")
DEPS_NOTE="Never search the whole disk or home directory (no find /, find ~, or find $HOME)."
[ -n "$MAIN_CHECKOUT" ] && DEPS_NOTE="This worktree has no node_modules. Read dependency source from $MAIN_CHECKOUT/node_modules instead. $DEPS_NOTE"

PROMPT="/pr-code-review $PR --headless $RUN_DIR
Repo: $REPO. Review PR #$PR on that repo (use gh pr diff $PR --repo $REPO). Write findings.json and summary.md in $RUN_DIR, then stop. Never post anything to GitHub.
$DEPS_NOTE"

# Clear outputs of any earlier attempt so a stale file cannot pass the checks.
worker_clear_outputs findings.json summary.md session_id claude-result.json

worker_run_claude "$PROMPT"
worker_collect_result

[ "$RC" -ne 0 ] && worker_fail "claude exited $RC$HINT"
[ -z "$SESSION_ID" ] && worker_fail "no session_id in claude output$HINT"
[ -s "$RUN_DIR/summary.md" ] || worker_fail "summary.md missing$HINT"
python3 - "$RUN_DIR/findings.json" <<'PY' || worker_fail "findings.json missing or invalid$HINT"
import json, sys
d = json.load(open(sys.argv[1]))
assert isinstance(d, list) and all(isinstance(x, dict) and {"file", "line", "body"} <= set(x) for x in d)
PY
# The dimension agents run on other models than the session, so a run billed to one model skipped them.
python3 - "$RESULT" <<'PY' || worker_fail "review skipped its dimension agents (one model in modelUsage)$HINT"
import json, sys
d = json.load(open(sys.argv[1]))
assert len(d.get("modelUsage") or {}) >= 2
PY

READY_DATA="$(python3 -c 'import json,sys;print(json.dumps({"run_dir":sys.argv[1],"session_id":sys.argv[2],"cwd":sys.argv[3]}))' "$RUN_DIR" "$SESSION_ID" "$LAUNCH_CWD")"
worker_event review_ready --data "$READY_DATA"
worker_run_alerts
echo "review ready: $RUN_DIR"
exit 0
