#!/usr/bin/env bash
# github-reply-prepare.sh — body assembly + idempotency check for the post-github adapter.
#
# What: parses owner/repo/PR number from the target URL, builds the combined comment body (draft plus
#   the "Fixed in ..." line), and checks whether the authenticated user already posted it. Never POSTs.
# When: called by agents/egress/github/post-github.md before its single POST attempt.
#
# Usage:
#   github-reply-prepare.sh --draft <text> --target <url> --thread-id <id> \
#     --thread-id-type <database_id|graphql_node_id> [--thread-database-id <n>] \
#     [--commit <sha>] [--pr <url>]
#
# Stdout (one JSON object):
#   already posted -> {"already_posted":true,"result":{<egress-result with status "posted">}}
#   not yet posted -> {"already_posted":false,"combined_draft":"...","owner":"...","repo":"...",
#                      "pr_number":"...","thread_database_id":"..."}
# Exit: 0 ok, 2 bad arguments. gh failures during the lookup are treated as "not yet posted".
set -euo pipefail

usage() {
  echo "usage: github-reply-prepare.sh --draft <text> --target <url> --thread-id <id> --thread-id-type <database_id|graphql_node_id> [--thread-database-id <n>] [--commit <sha>] [--pr <url>]" >&2
  exit 2
}

draft="" target="" thread_id="" thread_id_type="" thread_database_id="" commit="" pr=""
have_draft=0
while [ $# -gt 0 ]; do
  [ $# -ge 2 ] || usage
  case "$1" in
    --draft) draft="$2"; have_draft=1 ;;
    --target) target="$2" ;;
    --thread-id) thread_id="$2" ;;
    --thread-id-type) thread_id_type="$2" ;;
    --thread-database-id) thread_database_id="$2" ;;
    --commit) commit="$2" ;;
    --pr) pr="$2" ;;
    *) usage ;;
  esac
  shift 2
done

[ "$have_draft" = 1 ] && [ -n "$draft" ] && [ -n "$target" ] && [ -n "$thread_id" ] || usage
case "$thread_id_type" in
  database_id | graphql_node_id) ;;
  *) echo "error: --thread-id-type must be database_id or graphql_node_id, got '$thread_id_type'" >&2; exit 2 ;;
esac
case "$thread_database_id" in
  *[!0-9]*) echo "error: --thread-database-id must be numeric, got '$thread_database_id'" >&2; exit 2 ;;
esac

# Parse https://github.com/<owner>/<repo>/pull/<N>[#anchor]
path="${target#https://github.com/}"
if [ "$path" = "$target" ]; then
  echo "error: --target must start with https://github.com/, got '$target'" >&2
  exit 2
fi
owner="${path%%/*}"
path="${path#*/}"
repo="${path%%/*}"
path="${path#*/}"
path="${path#pull/}"
pr_number="${path%%[/#?]*}"
case "$pr_number" in
  '' | *[!0-9]*) echo "error: could not parse a PR number from '$target'" >&2; exit 2 ;;
esac
if [ -z "$owner" ] || [ -z "$repo" ]; then
  echo "error: could not parse owner/repo from '$target'" >&2
  exit 2
fi

# Fallback for the REST comment id: #discussion_r<N> anchor on the target URL.
if [ -z "$thread_database_id" ]; then
  anchor="${target#*#}"
  if [ "$anchor" != "$target" ] && [[ "$anchor" =~ ^discussion_r([0-9]+)$ ]]; then
    thread_database_id="${BASH_REMATCH[1]}"
  fi
fi

# Combined body. Never fabricate a SHA: only the one passed in is used.
combined_draft="$draft"
fix_line=""
if [ -n "$commit" ]; then
  fix_line="Fixed in [${commit:0:7}](https://github.com/${owner}/${repo}/commit/${commit})."
elif [ -n "$pr" ]; then
  fix_line="Fixed in ${pr}."
fi
if [ -n "$fix_line" ]; then
  combined_draft="${draft}"$'\n\n'"${fix_line}"
fi

emit_posted() {
  jq -n --arg url "$1" --arg tid "$thread_id" \
    '{already_posted:true,result:{schema_version:"1",posted:true,url:$url,thread_id:$tid,status:"posted"}}'
  exit 0
}

# Idempotency check: skip when the authenticated user already posted this reply.
my_login=$(gh api /user --jq '.login' 2>/dev/null || true)

if [ "$thread_id_type" = "database_id" ]; then
  # Top-level PR comment: no in_reply_to_id to match, so compare login + identical body.
  existing_url=$(gh api --paginate "/repos/${owner}/${repo}/issues/${pr_number}/comments" 2>/dev/null \
    | jq -r --arg me "$my_login" --arg body "$combined_draft" \
        '.[] | select(.user.login == $me and .body == $body) | .html_url' 2>/dev/null | head -1 || true)
  [ -z "$existing_url" ] || emit_posted "$existing_url"
elif [ -n "$thread_database_id" ]; then
  # Inline review thread: a reply by this user with matching in_reply_to_id.
  existing_url=$(gh api --paginate "/repos/${owner}/${repo}/pulls/${pr_number}/comments" 2>/dev/null \
    | jq -r --argjson id "$thread_database_id" --arg me "$my_login" \
        '.[] | select(.in_reply_to_id == $id and .user.login == $me) | .html_url' 2>/dev/null | head -1 || true)
  [ -z "$existing_url" ] || emit_posted "$existing_url"
else
  echo "post-github: warning: no thread_database_id available; skipping idempotency check" >&2
fi

jq -n --arg body "$combined_draft" --arg owner "$owner" --arg repo "$repo" \
  --arg pr "$pr_number" --arg tdi "$thread_database_id" \
  '{already_posted:false,combined_draft:$body,owner:$owner,repo:$repo,pr_number:$pr,thread_database_id:$tdi}'
