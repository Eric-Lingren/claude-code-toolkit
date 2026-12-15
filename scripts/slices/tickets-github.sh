#!/usr/bin/env bash
# tickets-github.sh — GitHub adapter for slice tickets.
#
# Usage: tickets-github.sh <request.json> --repo <Org/Repo>
#
# Validates the request against contracts/slice-ticket-request-schema.json
# (no gh call when invalid), runs the op through gh, prints one result JSON and
# validates it against contracts/slice-ticket-result-schema.json.
# Exit: 0 result is created/updated/exists, 1 failed or invalid, 2 bad usage.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONTRACTS="$HERE/../../contracts"
VALIDATE="$HERE/../shared/validate-schema.sh"
STAMP="$HERE/stamp_line.py"
HELPER="$HERE/tickets_github_helper.py"

REQ="" REPO=""
while [ $# -gt 0 ]; do
  case "$1" in
    --repo) REPO="${2:-}"; shift 2 ;;
    -h|--help) sed -n '2,/^set/p' "$0" | grep '^#' | sed 's/^# \?//'; exit 0 ;;
    *) if [ -z "$REQ" ]; then REQ="$1"; shift; else echo "unexpected arg: $1" >&2; exit 2; fi ;;
  esac
done
if [ -z "$REQ" ] || [ -z "$REPO" ]; then
  echo "usage: tickets-github.sh <request.json> --repo <Org/Repo>" >&2
  exit 2
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

emit() { # emit <op> <status> <ticket_id|""> <url|""> <error|"">
  python3 "$HELPER" result "$@" > "$TMP/result.json"
  if ! bash "$VALIDATE" --instance "$CONTRACTS/slice-ticket-result-schema.json" "$TMP/result.json" >/dev/null 2>"$TMP/verr"; then
    echo "result failed schema validation: $(cat "$TMP/verr")" >&2
    exit 1
  fi
  cat "$TMP/result.json"
  [ "$2" = "failed" ] && exit 1
  exit 0
}

if [ ! -f "$REQ" ]; then
  emit "find_by_title" failed "" "" "request file not found: $REQ"
fi
if ! bash "$VALIDATE" --instance "$CONTRACTS/slice-ticket-request-schema.json" "$REQ" >"$TMP/rerr" 2>&1; then
  OP="$(python3 "$HELPER" op "$REQ")"
  emit "$OP" failed "" "" "invalid request: $(tr '\n' ' ' < "$TMP/rerr")"
fi

jget() { python3 "$HELPER" get "$REQ" "$1"; }
OP="$(jget op)"

# gh wrapper: stdout to $TMP/out, stderr to $TMP/err
ghx() { gh "$@" >"$TMP/out" 2>"$TMP/err"; }
fail_gh() { emit "$OP" failed "" "" "$(tr '\n' ' ' < "$TMP/err" | sed 's/ *$//')"; }
num_of() { printf '%s' "${1##*/}" | tr -d '#'; }

find_existing() { # prints "<number><TAB><url>" for an exact-title match, nothing if none
  # Quoted as a phrase so colons and qualifiers in a title are not parsed.
  local phrase="${1//[\"\\]/ }"
  ghx issue list --repo "$REPO" --state all --search "\"$phrase\" in:title" --json number,title,url --limit 100 || return 2
  python3 "$HELPER" match "$1" "$TMP/out"
}

issue_db_id() { # sets DB_ID for an issue number
  ghx api "repos/$REPO/issues/$1" --jq .id || fail_gh
  DB_ID="$(tr -d '[:space:]' < "$TMP/out")"
}

is_linked() { # <list endpoint> <db id>
  ghx api --paginate "$1" --jq '.[].id' || fail_gh
  grep -qx "$2" "$TMP/out"
}

link_issue() { # link_issue <number> [skip-linked]
  local n="$1" skip="${2:-}" parent b
  parent="$(jget parent)"
  if [ -n "$parent" ]; then
    local subs="repos/$REPO/issues/$(num_of "$parent")/sub_issues"
    issue_db_id "$n"
    if [ -z "$skip" ] || ! is_linked "$subs" "$DB_ID"; then
      ghx api -X POST "$subs" -F "sub_issue_id=$DB_ID" || fail_gh
    fi
  fi
  local deps="repos/$REPO/issues/$n/dependencies/blocked_by"
  while IFS= read -r b <&3; do
    [ -z "$b" ] && continue
    issue_db_id "$(num_of "$b")"
    if [ -z "$skip" ] || ! is_linked "$deps" "$DB_ID"; then
      ghx api -X POST "$deps" -F "issue_id=$DB_ID" || fail_gh
    fi
  done 3< <(python3 "$HELPER" blockers "$REQ")
}

case "$OP" in
  find_by_title)
    TITLE="$(jget title)"
    found="$(find_existing "$TITLE")"; rc=$?
    [ $rc -ne 0 ] && fail_gh
    if [ -n "$found" ]; then emit find_by_title exists "${found%%$'\t'*}" "${found#*$'\t'}" ""
    else emit find_by_title failed "" "" "no issue titled: $TITLE"; fi
    ;;
  create)
    TITLE="$(jget title)"
    found="$(find_existing "$TITLE")"; rc=$?
    [ $rc -ne 0 ] && fail_gh
    jget body > "$TMP/body.md"
    if [ -n "$found" ]; then
      N="${found%%$'\t'*}"; URL="${found#*$'\t'}"
      # An identical body means an earlier run created this issue and may have
      # stopped before linking it. A different body is someone else's: leave it.
      ghx issue view "$N" --repo "$REPO" --json body,url || fail_gh
      python3 "$HELPER" split-view "$TMP/out" "$TMP/cur.md" > /dev/null
      if python3 "$HELPER" same-body "$TMP/cur.md" "$TMP/body.md"; then
        link_issue "$N" skip-linked
      else
        echo "issue #$N has this title but a different body; links not applied" >&2
      fi
      emit create exists "$N" "$URL" ""
    fi
    ghx issue create --repo "$REPO" --title "$TITLE" --body-file "$TMP/body.md" || fail_gh
    URL="$(grep -Eo 'https?://[^ ]+' "$TMP/out" | tail -1)"
    N="$(num_of "$URL")"
    link_issue "$N"
    emit create created "$N" "$URL" ""
    ;;
  stamp)
    TID="$(num_of "$(jget ticket_id)")"
    LINE="$(jget line)"
    ghx issue view --repo "$REPO" --json body,url -- "$TID" || fail_gh
    python3 "$HELPER" split-view "$TMP/out" "$TMP/cur.md" > "$TMP/url"
    python3 "$STAMP" apply --line "$LINE" --file "$TMP/cur.md" > "$TMP/new.md" || emit stamp failed "" "" "stamp_line.py failed"
    ghx issue edit --repo "$REPO" --body-file "$TMP/new.md" -- "$TID" || fail_gh
    emit stamp updated "$TID" "$(cat "$TMP/url")" ""
    ;;
esac
