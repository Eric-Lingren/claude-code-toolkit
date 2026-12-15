#!/usr/bin/env bash
# reviews.sh - list ready PR reviews and resume one.
#
#   reviews.sh            list ready reviews, oldest first (PR, title, wait)
#   reviews.sh open       open the oldest ready review           (alias: review-open)
#   reviews.sh open <PR>  open the ready review for that PR number (alias: review-open <PR>)
#   reviews.sh help       what each queue state means, what to do next (alias: review-help)
#   reviews.sh restore <PR>  put an opened review back in the ready list (alias: review-restore)
#   reviews.sh rerun <PR>    review the PR again from scratch (alias: review-rerun)
#   reviews.sh dismiss <PR>  take the PR out of the queue (alias: review-dismiss)
#   reviews.sh <n|PR>     legacy: list index (1 = oldest) or PR number
#
# "Open" means the review's Claude session in the terminal, not GitHub. You read
# the findings there and tell Claude to post (or not).
#
# Selecting appends an `approved` event, then resumes that review's saved claude
# session (`claude --resume <session_id>`) from the directory it ran in, without
# REVIEW_WORKER so posting is possible. Posting still needs approval inside the
# session. The resume sends a first message asking Claude to print summary.md as
# plain text (the Write preview of it renders too faint to read).
#
# Inside cmux it opens a new workspace, so the review never runs in the Review
# Watcher pane. When the review ran in a `wt` worktree (cwd on a branch, not
# detached), the workspace first runs `wt <branch> --no-sync`, which installs deps
# and makes the usual split panes, then resumes Claude in the main pane. A detached
# run worktree resumes in a workspace named "Review <repo>#<PR>", and this script
# builds the same layout itself with cmux new-split (client pane top-right, shell
# bottom-right, both cd'd to the run worktree; failed splits never block the
# review). Either way the Claude pane first runs report-pr.py, so the sidebar
# always shows a clickable PR link. Outside cmux, or if that fails, it
# runs in the current terminal, except under REVIEW_WATCHER_PANE=1 (set by the
# queue view), where it errors instead. The approval is recorded only once the
# session is opened.
#
# Test hooks: REVIEW_WATCHER_HOME, REVIEW_WATCHER_CLAUDE_BIN, REVIEW_WATCHER_GH,
# REVIEW_WATCHER_CMUX (cmux binary, default `cmux`), REVIEW_WATCHER_SPLIT_SLEEP
# (seconds between split retries, default 0.3).
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR" || exit 1
CMUX="${REVIEW_WATCHER_CMUX:-cmux}"

if [ $# -eq 0 ]; then
  exec python3 reviews.py show
fi
case "$1" in
  help|-h|--help) exec python3 reviews.py help ;;
  restore|rerun|dismiss)
    [ $# -eq 2 ] || { echo "usage: reviews.sh $1 <PR number>" >&2; exit 2; }
    exec python3 reviews.py "$1" "$2" ;;
esac

jget() { python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }

if [ "$1" = "open" ]; then
  if [ $# -ge 2 ]; then
    ROW=$(python3 reviews.py pick --pr "$2") || { echo "review-open: no ready review for PR $2 (run: reviews)" >&2; exit 1; }
  else
    ROW=$(python3 reviews.py pick 1) || { echo "review-open: no reviews ready" >&2; exit 1; }
  fi
else
  ROW=$(python3 reviews.py pick "$1") || { echo "reviews.sh: no ready review matches '$1'" >&2; exit 1; }
fi
REPO=$(printf '%s' "$ROW" | jget repo)
PR=$(printf '%s' "$ROW" | jget pr)
RID=$(printf '%s' "$ROW" | jget request_id)
SESSION=$(printf '%s' "$ROW" | jget session_id)
WCWD=$(printf '%s' "$ROW" | jget cwd)

if [ -z "$SESSION" ]; then
  echo "reviews.sh: no saved session for $REPO#$PR (request $RID)" >&2
  exit 1
fi
if [ ! -d "$WCWD" ]; then
  echo "reviews.sh: saved working directory is gone: $WCWD" >&2
  exit 1
fi

CFG=$(python3 reviews.py config)
BIN=$(printf '%s' "$CFG" | jget claude_bin)
CONFIG_DIR=$(printf '%s' "$CFG" | jget config_dir)

record_approval() {
  python3 events.py append approved --repo "$REPO" --pr "$PR" --request-id "$RID" >/dev/null \
    || { echo "reviews.sh: could not record approval" >&2; exit 1; }
}

FIRST_PROMPT="Print the review findings from summary.md in full as plain text, then ask whether to post them to the PR."
RESUME=$(printf 'cd %q && env -u REVIEW_WORKER CLAUDE_CONFIG_DIR=%q %q --resume %q %q' \
  "$WCWD" "$CONFIG_DIR" "$BIN" "$SESSION" "$FIRST_PROMPT")
# A `wt` worktree is on a branch; a detached run worktree has none.
BRANCH=$(git -C "$WCWD" symbolic-ref --quiet --short HEAD 2>/dev/null || true)
WS_COMMAND="$RESUME"
# `;` not `&&`: if wt fails, still resume (RESUME cds back to the worktree itself).
[ -n "$BRANCH" ] && WS_COMMAND=$(printf 'wt %q --no-sync; %s' "$BRANCH" "$RESUME")
# Sidebar PR link: cmux only finds one from a shell prompt on a branch, so a
# detached run worktree never got one. Report it from the Claude pane directly.
PR_URL="https://github.com/$REPO/pull/$PR"
# `&!` (zsh) backgrounds it as a disowned child of the pane shell. cmux denies
# socket lines from processes outside its tree (ppid chain), so the resends
# must not be detached; see report-pr.py.
WS_COMMAND=$(printf 'python3 %q %q %q &!; %s' "$DIR/report-pr.py" "$PR" "$PR_URL" "$WS_COMMAND")

SPLIT_SLEEP="${REVIEW_WATCHER_SPLIT_SLEEP:-0.3}"

# Print the first surface ref of workspace $1 (the Claude pane), retrying while the
# new workspace settles. Never uses the focused workspace's ids.
cmux_first_surface() {
  local s
  for _ in 1 2 3; do
    s=$("$CMUX" list-pane-surfaces --workspace "$1" 2>/dev/null | grep -oE 'surface:[0-9]+' | head -1)
    [ -n "$s" ] && { printf '%s\n' "$s"; return 0; }
    sleep "$SPLIT_SLEEP"
  done
  return 1
}

# Split right/down with retry; prints the new surface ref. cmux can drop a split
# while the source pane is still settling (same as _gx_new_split in .zshrc).
cmux_split() { # <right|down> <surface> <workspace>
  local s
  for _ in 1 2 3; do
    s=$("$CMUX" new-split "$1" --surface "$2" --workspace "$3" 2>/dev/null | grep -oE 'surface:[0-9]+' | head -1)
    [ -n "$s" ] && { printf '%s\n' "$s"; return 0; }
    sleep "$SPLIT_SLEEP"
  done
  return 1
}

cmux_cd() { # <surface> <dir>
  "$CMUX" send --surface "$1" "cd $(printf '%q' "$2")" >/dev/null 2>&1 || true
  "$CMUX" send-key --surface "$1" Return >/dev/null 2>&1 || true
}

# Detached run worktree: build the wt-style layout directly (Claude left, client
# top-right, shell bottom-right). Does not need zsh/.zshrc and never applies the
# wt "branch" label. Failures are reported but never block the review.
build_detached_splits() { # <workspace>
  local ws="$1" claude top bottom top_dir="$WCWD"
  [ -d "$WCWD/clients/web" ] && top_dir="$WCWD/clients/web"
  claude=$(cmux_first_surface "$ws") || { echo "review-open: could not find the Claude pane; no split panes" >&2; return 0; }
  if top=$(cmux_split right "$claude" "$ws"); then
    "$CMUX" rename-tab --surface "$top" "client" >/dev/null 2>&1 || true
    cmux_cd "$top" "$top_dir"
    if bottom=$(cmux_split down "$top" "$ws"); then
      cmux_cd "$bottom" "$WCWD"
    else
      echo "review-open: bottom-right split failed" >&2
    fi
  else
    echo "review-open: right split failed" >&2
  fi
  return 0
}

open_in_cmux() {
  [ -n "${CMUX_WORKSPACE_ID:-}" ] && command -v "$CMUX" >/dev/null 2>&1 || return 1
  local out ws
  out=$("$CMUX" new-workspace --cwd "$WCWD" --command "$WS_COMMAND" 2>/dev/null) || return 1
  ws=$(printf '%s' "$out" | grep -oE 'workspace:[0-9]+' | head -1)
  # Created but no ref to rename: still opened, so do not fall back. In wt mode
  # _gx_open_worktree renames it again to the branch.
  [ -n "$ws" ] || return 0
  "$CMUX" rename-workspace --workspace "$ws" "Review ${REPO##*/}#$PR" >/dev/null 2>&1 || true
  # Branch mode: `wt` in the workspace builds the splits. Detached: build them here.
  [ -z "$BRANCH" ] && build_detached_splits "$ws"
  "$CMUX" select-workspace --workspace "$ws" >/dev/null 2>&1 || true
}

if open_in_cmux; then
  record_approval
  if [ -n "$BRANCH" ]; then
    echo "Opened $REPO#$PR in its own workspace (wt $BRANCH)."
  else
    echo "Opened $REPO#$PR in its own workspace (Review ${REPO##*/}#$PR)."
  fi
  exit 0
fi

if [ -n "${REVIEW_WATCHER_PANE:-}" ]; then
  echo "review-open: could not open a cmux workspace for $REPO#$PR. Run review-open from another terminal." >&2
  exit 1
fi

record_approval

cd "$WCWD" || exit 1
exec env -u REVIEW_WORKER CLAUDE_CONFIG_DIR="$CONFIG_DIR" "$BIN" --resume "$SESSION" "$FIRST_PROMPT"
