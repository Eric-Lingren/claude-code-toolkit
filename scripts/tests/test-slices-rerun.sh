#!/usr/bin/env bash
# Tests slices/create_pending.py re-run behaviour with a stub gh on PATH.
# S1 already has a ticket_url; only S2 and S3 may be created. Never calls the
# real gh or the network. Exit 0 = all pass, 1 = any failure.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SLICES="$HERE/../slices"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"
cat > "$TMP/bin/gh" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$GH_LOG"
if [ -n "${GH_FAIL_CREATE:-}" ] && [ "$1 $2" = "issue create" ]; then exit 1; fi
if [ -n "${GH_LOCK:-}" ] && [ "$1 $2" = "issue create" ]; then chmod a-w "$GH_LOCK"; fi
case "$1 $2" in
  "issue list") echo '[]' ;;
  "issue create")
    n=$(( $(cat "$GH_COUNT") + 1 )); echo "$n" > "$GH_COUNT"
    echo "https://github.com/o/r/issues/$n" ;;
  api*) case "$*" in *POST*) echo "{}" ;; *) echo "9001" ;; esac ;;
esac
exit 0
STUB
chmod +x "$TMP/bin/gh"
export GH_LOG="$TMP/log" GH_COUNT="$TMP/count"
: > "$GH_LOG"; echo 10 > "$GH_COUNT"
export PATH="$TMP/bin:$PATH"

PASS=0; FAIL=0
check() {
  if [ "$2" = "$3" ]; then echo "  PASS: $1"; PASS=$((PASS+1))
  else echo "  FAIL: $1"; echo "    expected: $2"; echo "    actual:   $3"; FAIL=$((FAIL+1)); fi
}

# Fixture: three slices, S1 already ticketed, S2 and S3 depend on S1.
python3 - "$TMP" <<'PY'
import json, sys
tmp = sys.argv[1]
def spec(sid, deps, url=None):
    return {"id": sid, "title": f"Slice {sid}",
            "files": [{"path": f"src/{sid.lower()}.py", "kind": "new"}],
            "est_code_lines": 40, "est_test_lines": 10, "change": "Does one thing. Tested.",
            "predicted_flags": [], "depends_on": deps, "floor": False,
            "first_wave": not deps, "stack_recommended": None, "ticket_url": url}
specs = [spec("S1", [], "https://github.com/o/r/issues/5"), spec("S2", ["S1"]), spec("S3", ["S1"])]
score = {"complexity": 1, "explanation": "canned", "review_flags": []}
gate = {"size_label": "S", "review_label": "easy", "band": "green", "band_reason": "small", "flags": []}
json.dump(specs, open(f"{tmp}/specs.json", "w"))
json.dump({s["id"]: score for s in specs}, open(f"{tmp}/scores.json", "w"))
json.dump({s["id"]: gate for s in specs}, open(f"{tmp}/gates.json", "w"))
json.dump({"schema_version": "4", "producer": "to-seed", "source": None, "title": "Demo",
           "slug": "demo", "created": "2026-12-02T00:00:00Z", "status": "ready",
           "summary": "s", "decisions": ["d"], "open_threads": [], "next_action": "n"},
          open(f"{tmp}/20261202-0000-demo.json", "w"))
PY

echo "=== create_pending re-run ==="
FILE="$(python3 "$SLICES/slices_file.py" build --seed "$TMP/20261202-0000-demo.json" \
  --verdict split --specs "$TMP/specs.json" --scores "$TMP/scores.json" \
  --gates "$TMP/gates.json" --out-dir "$TMP/out")"
check "fixture builds" "0" "$?"

cp "$FILE" "$TMP/fresh.json"
listed() { python3 -c 'import json,sys; rs=json.load(sys.stdin)["requests"]; print(*[r[sys.argv[1]] for r in rs])' "$1"; }
pending() { python3 "$SLICES/slices_file.py" pending "$FILE" | tr '\n' ' ' | sed 's/ $//'; }

echo "-- dry run and next wave write nothing --"
OUT="$(python3 "$SLICES/create_pending.py" "$FILE" --dry-run)"
check "dry run lists pending" "S2 S3" "$(printf '%s' "$OUT" | listed slice)"
OUT="$(python3 "$SLICES/create_pending.py" "$FILE" --next-wave --team ENG)"
check "next wave carries team" "ENG ENG" "$(printf '%s' "$OUT" | listed team)"
check "next wave names the ticket blocker" "2" "$(printf '%s' "$OUT" | grep -c 'Blocked by: 5')"
check "no gh calls" "0" "$(wc -l < "$GH_LOG" | tr -d ' ')"

echo "-- adapter failure --"
GH_FAIL_CREATE=1 python3 "$SLICES/create_pending.py" "$FILE" --repo o/r >/dev/null 2>&1
check "adapter failure exits 1" "1" "$?"
check "nothing written back" "S2 S3" "$(pending)"

echo "-- write-back failure --"
if [ "$(id -u)" != "0" ]; then
  GH_LOCK="$(dirname "$FILE")" python3 "$SLICES/create_pending.py" "$FILE" --repo o/r >/dev/null 2>"$TMP/err"
  check "write-back failure exits 3" "3" "$?"
  check "says do not re-create" "1" "$(grep -c 'do not re-create' "$TMP/err")"
  chmod u+w "$(dirname "$FILE")"
  check "write-back failure keeps the file whole" "S2 S3" "$(pending)"
fi
cp "$TMP/fresh.json" "$FILE"
: > "$GH_LOG"; echo 10 > "$GH_COUNT"

OUT="$(python3 "$SLICES/create_pending.py" "$FILE" --repo o/r 2>"$TMP/err")"
check "create_pending exits 0" "0" "$?"
check "only two issues created" "2" "$(grep -c '^issue create' "$GH_LOG")"
check "S1 not recreated" "0" "$(grep -c 'Slice S1' "$GH_LOG")"
check "S2 created" "1" "$(grep -c 'issue create.*Slice S2' "$GH_LOG")"
check "S3 created" "1" "$(grep -c 'issue create.*Slice S3' "$GH_LOG")"

urls="$(python3 -c 'import json,sys; print(" ".join(str(s["ticket_url"]) for s in json.load(open(sys.argv[1]))["slices"]))' "$FILE")"
check "URLs written back" "https://github.com/o/r/issues/5 https://github.com/o/r/issues/11 https://github.com/o/r/issues/12" "$urls"
python3 "$SLICES/slices_file.py" validate "$FILE" >/dev/null 2>&1
check "file validates" "0" "$?"
check "nothing pending" "" "$(python3 "$SLICES/slices_file.py" pending "$FILE")"

echo "-- second run creates nothing --"
before="$(grep -c '^issue create' "$GH_LOG")"
python3 "$SLICES/create_pending.py" "$FILE" --repo o/r >/dev/null 2>&1
check "second run exits 0" "0" "$?"
check "no new creates" "$before" "$(grep -c '^issue create' "$GH_LOG")"

echo "-- rebuild keeps ticket urls --"
rebuild() {
  python3 "$SLICES/slices_file.py" build --seed "$TMP/20261202-0000-demo.json" \
    --verdict split --specs "$1" --scores "$TMP/scores.json" \
    --gates "$TMP/gates.json" --out-dir "$TMP/out" >/dev/null 2>&1
}
rebuild "$TMP/specs.json"
check "rebuild exits 0" "0" "$?"
check "still nothing pending" "" "$(pending)"
sed 's/Slice S2/Renamed/' "$TMP/specs.json" > "$TMP/renamed.json"
rebuild "$TMP/renamed.json"
check "renamed ticketed slice refused" "1" "$?"

echo; echo "passed: $PASS failed: $FAIL"
[ "$FAIL" -eq 0 ]
