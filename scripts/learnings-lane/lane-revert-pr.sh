#!/usr/bin/env bash
# lane-revert-pr.sh - revert one merged lane PR and open a DRAFT revert PR. Never merges.
#
#   lane-revert-pr.sh <pr_number> <target> <merge_sha> [--url <pr_url>] [--mainline]
#
# Runs: git switch -c revert/lane-<target>-pr<pr_number> origin/main
#       git revert --no-edit [-m 1] <merge_sha>
#       git push -u origin HEAD
#       gh pr create --draft
# --mainline adds -m 1 (the merge commit has two parents).
# Every argument is passed to git/gh as one quoted word; nothing is interpolated into a shell string.
# Exit 2 on bad arguments.
set -uo pipefail

die() { echo "lane-revert-pr: $*" >&2; exit "${2:-1}"; }
usage() { echo "usage: lane-revert-pr.sh <pr_number> <target> <merge_sha> [--url <pr_url>] [--mainline]" >&2; exit 2; }

[ $# -ge 3 ] || usage
PR="$1"; TARGET="$2"; SHA="$3"; shift 3
URL=""; MAINLINE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --url) [ $# -ge 2 ] || usage; URL="$2"; shift 2 ;;
    --mainline) MAINLINE=1; shift ;;
    *) usage ;;
  esac
done

[[ "$PR" =~ ^[0-9]+$ ]] || die "pr_number must be digits: $PR" 2
[[ "$SHA" =~ ^[0-9a-fA-F]{7,64}$ ]] || die "merge_sha must be hex: $SHA" 2
[[ "$TARGET" =~ ^[A-Za-z0-9._-]+$ ]] || die "target has unsafe characters: $TARGET" 2

BRANCH="revert/lane-${TARGET}-pr${PR}"
TITLE="Revert lane PR #${PR}: ${TARGET} benchmark score dropped"
BODY="Reverts ${URL:-$SHA}. The skill benchmark score dropped after this lane PR merged."

ARGS=(--no-edit)
[ "$MAINLINE" -eq 1 ] && ARGS+=(-m 1)

git switch -c "$BRANCH" origin/main || exit 1
git revert "${ARGS[@]}" "$SHA" || exit 1
git push -u origin HEAD || exit 1
gh pr create --draft --title "$TITLE" --body "$BODY"
