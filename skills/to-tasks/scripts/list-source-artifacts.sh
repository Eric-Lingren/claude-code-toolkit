#!/usr/bin/env bash
# list-source-artifacts.sh: list the source files /to-tasks can break into tasks.
#
# Usage: bash list-source-artifacts.sh [REPO_ROOT]
#   REPO_ROOT defaults to the current directory.
#
# Prints one path per line, relative to REPO_ROOT, sorted:
#   docs/prd/*.html, docs/prd/*.md  (PRDs)
#   docs/seeds/*.json               (seeds from /to-seed)
# A missing or empty directory prints nothing and is not an error. Runs under
# bash, so a glob that matches nothing never aborts the way it does in zsh.
# Exit: 0 always, except 2 when REPO_ROOT is not a directory.
set -euo pipefail
shopt -s nullglob

root="${1:-.}"
if [[ ! -d "$root" ]]; then
  echo "error: not a directory: $root" >&2
  exit 2
fi
cd "$root"

files=(docs/prd/*.html docs/prd/*.md docs/seeds/*.json)
# ${files[@]+...}: macOS bash 3.2 treats an empty array as unbound under set -u.
for f in ${files[@]+"${files[@]}"}; do
  [[ -f "$f" ]] && printf '%s\n' "$f"
done | LC_ALL=C sort
exit 0
