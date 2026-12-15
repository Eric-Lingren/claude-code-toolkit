#!/usr/bin/env bash
# resolve-labels.sh <org/repo> <idea|fix|bug>
# Prints the comma-separated issue labels for an idea label, read from the
# repo's idea_labels map in repo-policy.json. "bug" is an alias for "fix".
# Exit 0 ok; 1 repo has no idea_labels (not an idea target) or kind unmapped; 2 usage.
# REPO_POLICY env overrides the policy file path (tests).
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
POLICY="${REPO_POLICY:-$HERE/../../resources/repo-policy.json}"

if [ $# -ne 2 ]; then echo "usage: resolve-labels.sh <org/repo> <idea|fix|bug>" >&2; exit 2; fi
repo="$1"; kind="$2"
[ "$kind" = "bug" ] && kind="fix"
case "$kind" in idea|fix) ;; *) echo "unknown idea label: $2 (expected idea, fix or bug)" >&2; exit 2 ;; esac

if ! jq -e --arg r "$repo" '.[$r].idea_labels | type == "object"' "$POLICY" >/dev/null 2>&1; then
  echo "$repo is not an idea target (no idea_labels entry in repo-policy.json)" >&2
  exit 1
fi
out="$(jq -r --arg r "$repo" --arg k "$kind" '.[$r].idea_labels[$k] // empty | join(",")' "$POLICY")"
if [ -z "$out" ]; then
  echo "$repo has no idea_labels mapping for '$kind'" >&2
  exit 1
fi
printf '%s\n' "$out"
