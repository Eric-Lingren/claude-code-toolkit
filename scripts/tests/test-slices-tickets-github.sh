#!/usr/bin/env bash
# Tests slices/tickets-github.sh with a stub gh on PATH that records argv.
# Never calls the real gh or the network. Exit 0 = all pass, 1 = any failure.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/../slices/tickets-github.sh"
VALIDATE="$HERE/../shared/validate-schema.sh"
RESULT_SCHEMA="$HERE/../../contracts/slice-ticket-result-schema.json"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"
cat > "$TMP/bin/gh" <<'STUB'
#!/usr/bin/env bash
# Records one line per call: args joined by space.
echo "$*" >> "$GH_LOG"
if [ -n "${GH_FAIL:-}" ]; then echo "stub gh: boom" >&2; exit 1; fi
if [ -n "${GH_FAIL_MATCH:-}" ] && [[ "$*" == *"$GH_FAIL_MATCH"* ]]; then echo "stub gh: boom" >&2; exit 1; fi
case "$1 $2" in
  "issue list")   cat "$GH_LIST_FILE" ;;
  "issue create") echo "https://github.com/o/r/issues/77" ;;
  "issue view")   python3 "$GH_VIEW_PY" "$GH_BODY_FILE" ;;
  "issue edit")
    while [ $# -gt 0 ]; do [ "$1" = "--body-file" ] && cp "$2" "$GH_BODY_FILE"; shift; done ;;
  api*) case "$*" in *POST*) echo "{}" ;; *--paginate*) echo "${GH_LINKED:-}" ;; *) echo "9001" ;; esac ;;
esac
exit 0
STUB
chmod +x "$TMP/bin/gh"
cat > "$TMP/view.py" <<'PY'
import json, sys
print(json.dumps({"body": open(sys.argv[1]).read(), "url": "https://github.com/o/r/issues/5"}))
PY
export GH_LOG="$TMP/log" GH_LIST_FILE="$TMP/list.json" GH_BODY_FILE="$TMP/body.md" GH_VIEW_PY="$TMP/view.py"
export PATH="$TMP/bin:$PATH"

PASS=0; FAIL=0
check() {
  if [ "$2" = "$3" ]; then echo "  PASS: $1"; PASS=$((PASS+1))
  else echo "  FAIL: $1"; echo "    expected: $2"; echo "    actual:   $3"; FAIL=$((FAIL+1)); fi
}
reset() { : > "$GH_LOG"; echo '[]' > "$GH_LIST_FILE"; : > "$GH_BODY_FILE"; unset GH_FAIL GH_FAIL_MATCH GH_LINKED; }
calls() { grep -c -- "$1" "$GH_LOG" || true; }
field() { python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }
run() { OUT="$(bash "$SCRIPT" "$1" --repo o/r 2>"$TMP/stderr")"; RC=$?; }
valid_result() {
  printf '%s' "$OUT" > "$TMP/res.json"
  bash "$VALIDATE" --instance "$RESULT_SCHEMA" "$TMP/res.json" >/dev/null 2>&1
  check "$1 result passes result schema" "0" "$?"
}

echo "=== tickets-github.sh ==="

echo "-- invalid request --"
reset
echo '{"op":"create","body":"x","parent":null,"blocked_by":[]}' > "$TMP/bad.json"
run "$TMP/bad.json"
check "exit non-zero" "1" "$RC"
check "zero gh calls" "0" "$(wc -l < "$GH_LOG" | tr -d ' ')"
check "status failed" "failed" "$(printf '%s' "$OUT" | field status)"
valid_result "invalid"

echo "-- existing title --"
reset
echo '[{"number":42,"title":"Add export","url":"https://github.com/o/r/issues/42"},{"number":43,"title":"Add export service","url":"u"}]' > "$GH_LIST_FILE"
echo '{"op":"create","title":"Add export","body":"b","parent":null,"blocked_by":[]}' > "$TMP/req.json"
run "$TMP/req.json"
check "exit 0" "0" "$RC"
check "status exists" "exists" "$(printf '%s' "$OUT" | field status)"
check "ticket id" "42" "$(printf '%s' "$OUT" | field ticket_id)"
check "no create call" "0" "$(calls 'issue create')"
valid_result "exists"

echo "-- create with parent and two blockers --"
reset
echo '{"op":"create","title":"New one","body":"## Why\nx\n","parent":"10","blocked_by":["11","12"]}' > "$TMP/req.json"
run "$TMP/req.json"
check "exit 0" "0" "$RC"
check "status created" "created" "$(printf '%s' "$OUT" | field status)"
check "ticket id" "77" "$(printf '%s' "$OUT" | field ticket_id)"
check "one issue create" "1" "$(calls 'issue create')"
check "one sub_issues call" "1" "$(calls 'sub_issues')"
check "two blocked_by calls" "2" "$(calls 'dependencies/blocked_by')"
order="$(grep -E 'issue create|POST' "$GH_LOG" | sed -E 's/.*(issue create|sub_issues|blocked_by).*/\1/' | tr '\n' ',')"
check "call order" "issue create,sub_issues,blocked_by,blocked_by," "$order"
check "sub_issues targets parent" "1" "$(grep -c 'repos/o/r/issues/10/sub_issues' "$GH_LOG")"
check "blocked_by targets new issue" "2" "$(grep -c 'repos/o/r/issues/77/dependencies/blocked_by' "$GH_LOG")"
valid_result "create"

echo "-- stamp twice --"
reset
printf '## Why\nx\n' > "$GH_BODY_FILE"
echo '{"op":"stamp","ticket_id":"5","line":"Size budget: green, about 100 code lines or fewer, expected flags: none"}' > "$TMP/req.json"
run "$TMP/req.json"; check "first stamp exit 0" "0" "$RC"; valid_result "stamp 1"
run "$TMP/req.json"; check "second stamp exit 0" "0" "$RC"; valid_result "stamp 2"
check "status updated" "updated" "$(printf '%s' "$OUT" | field status)"
check "one Size budget line" "1" "$(grep -c '^Size budget:' "$GH_BODY_FILE")"
check "edit used --body-file" "2" "$(grep -c 'issue edit .*--body-file .* -- 5$' "$GH_LOG")"

echo "-- colon title is searched as a phrase --"
reset
echo '{"op":"find_by_title","title":"fix: label:bug \"quoted\""}' > "$TMP/req.json"
run "$TMP/req.json"
check "title quoted in search" "1" "$(grep -c -F -- '--search "fix: label:bug  quoted " in:title' "$GH_LOG")"

echo "-- find_by_title --"
reset
echo '[{"number":42,"title":"Add export","url":"https://github.com/o/r/issues/42"}]' > "$GH_LIST_FILE"
echo '{"op":"find_by_title","title":"Add export"}' > "$TMP/req.json"
run "$TMP/req.json"
check "found exit 0" "0" "$RC"
check "found status" "exists" "$(printf '%s' "$OUT" | field status)"
check "found id" "42" "$(printf '%s' "$OUT" | field ticket_id)"
check "found url" "https://github.com/o/r/issues/42" "$(printf '%s' "$OUT" | field url)"
echo '{"op":"find_by_title","title":"Missing"}' > "$TMP/req.json"
run "$TMP/req.json"
check "not found exit 1" "1" "$RC"
check "not found error" "1" "$(printf '%s' "$OUT" | field error | grep -c 'no issue titled')"

echo "-- existing issue with our body gets missing links --"
reset
echo '[{"number":77,"title":"New one","url":"https://github.com/o/r/issues/77"}]' > "$GH_LIST_FILE"
printf 'b\n' > "$GH_BODY_FILE"
echo '{"op":"create","title":"New one","body":"b","parent":"10","blocked_by":["11"]}' > "$TMP/req.json"
run "$TMP/req.json"
check "status exists" "exists" "$(printf '%s' "$OUT" | field status)"
check "no create call" "0" "$(calls 'issue create')"
check "parent linked" "1" "$(calls 'POST repos/o/r/issues/10/sub_issues')"
check "blocker linked" "1" "$(calls 'POST repos/o/r/issues/77/dependencies/blocked_by')"
: > "$GH_LOG"; export GH_LINKED=9001
run "$TMP/req.json"
check "already linked: exit 0" "0" "$RC"
check "already linked: no POST" "0" "$(calls 'POST')"

echo "-- failure after the issue exists --"
for match in "sub_issues" "dependencies/blocked_by" "--jq .id"; do
  reset
  export GH_FAIL_MATCH="$match"
  echo '{"op":"create","title":"New one","body":"b","parent":"10","blocked_by":["11"]}' > "$TMP/req.json"
  run "$TMP/req.json"
  check "$match: exit 1" "1" "$RC"
  check "$match: status failed" "failed" "$(printf '%s' "$OUT" | field status)"
  check "$match: gh stderr" "1" "$(printf '%s' "$OUT" | field error | grep -c 'stub gh: boom')"
  check "$match: issue was created" "1" "$(calls 'issue create')"
done

echo "-- gh failure --"
reset
export GH_FAIL=1
echo '{"op":"create","title":"New one","body":"b","parent":null,"blocked_by":[]}' > "$TMP/req.json"
run "$TMP/req.json"
check "exit non-zero" "1" "$RC"
check "status failed" "failed" "$(printf '%s' "$OUT" | field status)"
check "error has gh stderr" "1" "$(printf '%s' "$OUT" | field error | grep -c 'stub gh: boom')"
valid_result "failure"

echo "=== $PASS passed, $FAIL failed ==="
[ "$FAIL" -eq 0 ]
