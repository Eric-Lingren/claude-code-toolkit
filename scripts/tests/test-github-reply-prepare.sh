#!/usr/bin/env bash
# Tests for egress/github-reply-prepare.sh. gh is stubbed via a PATH shim; the real gh is never called.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/../egress/github-reply-prepare.sh"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"
cat > "$TMP/bin/gh" <<'SHIM'
#!/usr/bin/env bash
if [ "$1" = "api" ] && [ "$2" = "/user" ]; then echo "me"; exit 0; fi
for a in "$@"; do
  case "$a" in
    */issues/*/comments) cat "$ISSUE_COMMENTS_JSON"; exit 0 ;;
    */pulls/*/comments) cat "$PULL_COMMENTS_JSON"; exit 0 ;;
  esac
done
exit 1
SHIM
chmod +x "$TMP/bin/gh"
export PATH="$TMP/bin:$PATH"
export ISSUE_COMMENTS_JSON="$TMP/issue.json" PULL_COMMENTS_JSON="$TMP/pull.json"
echo '[]' > "$ISSUE_COMMENTS_JSON"; echo '[]' > "$PULL_COMMENTS_JSON"

FAILS=0
fail() { echo "FAIL: $1"; FAILS=$((FAILS + 1)); }
pass() { echo "PASS: $1"; }

TARGET="https://github.com/acme/widgets/pull/42#discussion_r777"
SHA="0123456789abcdef0123456789abcdef01234567"

# 1. commit: fix line with short sha and permalink; fields parsed from target; id from anchor
out=$(bash "$SCRIPT" --draft "Done." --target "$TARGET" --thread-id NODE --thread-id-type graphql_node_id --commit "$SHA" 2>/dev/null); rc=$?
want=$'Done.\n\nFixed in [0123456](https://github.com/acme/widgets/commit/'"$SHA"').'
if [ "$rc" -eq 0 ] && [ "$(jq -r .already_posted <<<"$out")" = false ] \
  && [ "$(jq -r .combined_draft <<<"$out")" = "$want" ] \
  && [ "$(jq -r '[.owner,.repo,.pr_number,.thread_database_id]|join(" ")' <<<"$out")" = "acme widgets 42 777" ]; then
  pass "commit body + parsed fields + anchor fallback"
else
  fail "commit body (rc=$rc): $out"
fi

# 2. pr only -> 'Fixed in <pr>.'; neither -> bare draft
out=$(bash "$SCRIPT" --draft "Done." --target "$TARGET" --thread-id N --thread-id-type graphql_node_id --pr https://github.com/acme/widgets/pull/42 2>/dev/null)
[ "$(jq -r .combined_draft <<<"$out")" = $'Done.\n\nFixed in https://github.com/acme/widgets/pull/42.' ] && pass "pr-only fix line" || fail "pr-only: $out"
out=$(bash "$SCRIPT" --draft "Done." --target "$TARGET" --thread-id N --thread-id-type graphql_node_id 2>/dev/null)
[ "$(jq -r .combined_draft <<<"$out")" = "Done." ] && pass "no fix line" || fail "no fix line: $out"

# 3. top-level: identical body by me -> already posted; other author or body -> not posted
echo '[{"user":{"login":"me"},"body":"Done.","html_url":"https://x/1"}]' > "$ISSUE_COMMENTS_JSON"
out=$(bash "$SCRIPT" --draft "Done." --target "https://github.com/acme/widgets/pull/42" --thread-id 9 --thread-id-type database_id 2>/dev/null)
if [ "$(jq -r .already_posted <<<"$out")" = true ] && [ "$(jq -r .result.url <<<"$out")" = "https://x/1" ] \
  && [ "$(jq -r .result.status <<<"$out")" = posted ] && [ "$(jq -r .result.thread_id <<<"$out")" = 9 ]; then
  pass "top-level duplicate detected"
else
  fail "top-level duplicate: $out"
fi
echo '[{"user":{"login":"other"},"body":"Done.","html_url":"https://x/1"},{"user":{"login":"me"},"body":"Different","html_url":"https://x/2"}]' > "$ISSUE_COMMENTS_JSON"
out=$(bash "$SCRIPT" --draft "Done." --target "https://github.com/acme/widgets/pull/42" --thread-id 9 --thread-id-type database_id 2>/dev/null)
[ "$(jq -r .already_posted <<<"$out")" = false ] && pass "top-level non-duplicate" || fail "top-level non-duplicate: $out"

# 4. inline: my reply with matching in_reply_to_id -> already posted; otherwise not
echo '[{"in_reply_to_id":777,"user":{"login":"me"},"html_url":"https://x/r"},{"in_reply_to_id":778,"user":{"login":"me"},"html_url":"https://x/o"}]' > "$PULL_COMMENTS_JSON"
out=$(bash "$SCRIPT" --draft "Done." --target "$TARGET" --thread-id N --thread-id-type graphql_node_id 2>/dev/null)
[ "$(jq -r .already_posted <<<"$out")" = true ] && [ "$(jq -r .result.url <<<"$out")" = "https://x/r" ] && pass "inline duplicate detected" || fail "inline duplicate: $out"
out=$(bash "$SCRIPT" --draft "Done." --target "$TARGET" --thread-id N --thread-id-type graphql_node_id --thread-database-id 999 2>/dev/null)
[ "$(jq -r .already_posted <<<"$out")" = false ] && pass "inline explicit id, no match" || fail "inline non-match: $out"

# 5. inline with no id anywhere: warn on stderr, not posted
out=$(bash "$SCRIPT" --draft "Done." --target "https://github.com/acme/widgets/pull/42" --thread-id N --thread-id-type graphql_node_id 2>"$TMP/err")
if [ "$(jq -r .already_posted <<<"$out")" = false ] && grep -q warning "$TMP/err"; then pass "missing id warns and skips check"; else fail "missing id: $out"; fi

# 6. bad args -> exit 2, usage/error on stderr, no stdout
for argv in "" "--draft x" "--draft x --target https://github.com/a/b/pull/1 --thread-id 1 --thread-id-type bogus" \
  "--draft x --target https://example.com/a/b/pull/1 --thread-id 1 --thread-id-type database_id" \
  "--draft x --target https://github.com/a/b/pull/abc --thread-id 1 --thread-id-type database_id" \
  "--draft x --target https://github.com/a/b/pull/1 --thread-id 1 --thread-id-type database_id --thread-database-id 1x" \
  "--bogus 1"; do
  # shellcheck disable=SC2086
  out=$(bash "$SCRIPT" $argv 2>"$TMP/err"); rc=$?
  if [ "$rc" -eq 2 ] && [ -z "$out" ] && [ -s "$TMP/err" ]; then pass "rejected: '$argv'"; else fail "reject '$argv' (rc=$rc)"; fi
done

echo
if [ "$FAILS" -gt 0 ]; then echo "$FAILS failed"; exit 1; fi
echo "all passed"
