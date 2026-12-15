#!/usr/bin/env bash
# Tests for skill-regression-watcher/launchd.sh and render-plist.py.
# launchctl is a fake binary and the LaunchAgents dir is a temp dir; nothing touches real launchd or ~/Library.
#
# Usage: bash test-skill-regression-launchd.sh
set -uo pipefail

SCRIPTS_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SCRIPT="$SCRIPTS_DIR/skill-regression-watcher/launchd.sh"
PASS=0; FAIL=0
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
assert_pass() { echo "  PASS: $1"; PASS=$((PASS + 1)); }
assert_fail() { echo "  FAIL: $1"; FAIL=$((FAIL + 1)); }
assert_eq() { if [ "$1" = "$2" ]; then assert_pass "$3"; else assert_fail "$3 (expected '$2', got '$1')"; fi; }
assert_contains() { if printf '%s' "$1" | grep -qF -- "$2"; then assert_pass "$3"; else assert_fail "$3 ('$2' not in: $1)"; fi; }

mkdir -p "$TMP/bin"
cat > "$TMP/bin/launchctl" <<'F'
#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
if [ "$1" = "print" ]; then [ -f "$FAKE_LOADED" ] && echo "state = running" && exit 0; exit 113; fi
if [ "$1" = "bootstrap" ]; then [ -n "${FAKE_BOOTSTRAP_FAIL:-}" ] && exit 5; touch "$FAKE_LOADED"; fi
if [ "$1" = "bootout" ]; then rm -f "$FAKE_LOADED"; fi
exit 0
F
# plutil ships with macOS only. Where it is missing (Linux CI), stand in a small plistlib-based
# shim covering the two forms launchd.sh and this test use: `-lint file` and `-extract key raw file`.
if ! command -v plutil >/dev/null 2>&1; then
  cat > "$TMP/bin/plutil" <<'F'
#!/usr/bin/env python3
import plistlib, sys
a = sys.argv[1:]
try:
    if a[0] == "-lint":
        plistlib.load(open(a[-1], "rb")); sys.exit(0)
    if a[0] == "-extract" and a[2] == "raw":
        node = plistlib.load(open(a[3], "rb"))
        for part in a[1].split("."):
            node = node[int(part)] if isinstance(node, list) else node[part]
        print("true" if node is True else "false" if node is False else node)
        sys.exit(0)
except Exception as e:
    print(e, file=sys.stderr); sys.exit(1)
sys.exit(2)
F
fi
chmod +x "$TMP/bin/"*
export PATH="$TMP/bin:$PATH"

export FAKE_LOG="$TMP/launchctl.log" FAKE_LOADED="$TMP/loaded"
export SKILL_REGRESSION_WATCHER_LAUNCHCTL="$TMP/bin/launchctl"
export SKILL_REGRESSION_WATCHER_LAUNCH_AGENTS_DIR="$TMP/agents"
export SKILL_REGRESSION_WATCHER_HOME="$TMP/state"
unset SKILL_REGRESSION_WATCHER_LABEL SKILL_REGRESSION_WATCHER_REPO
UID_N=$(id -u)
LABEL=local.skill-regression-watcher
PLIST="$TMP/agents/$LABEL.plist"

echo "usage"
bash "$SCRIPT" bogus >/dev/null 2>&1; assert_eq "$?" "2" "unknown verb exits 2"
bash "$SCRIPT" >/dev/null 2>&1; assert_eq "$?" "2" "no verb exits 2"

echo "status before install"
out=$(bash "$SCRIPT" status 2>&1); rc=$?
assert_eq "$rc" "1" "status exits 1 when not loaded"
assert_contains "$out" "missing" "status reports plist missing"

echo "install"
out=$(bash "$SCRIPT" install 2>&1); rc=$?
assert_eq "$rc" "0" "install exits 0"
assert_eq "$(plutil -lint "$PLIST" >/dev/null 2>&1; echo $?)" "0" "plist passes plutil -lint"
assert_eq "$(plutil -extract Label raw "$PLIST")" "$LABEL" "Label"
assert_eq "$(plutil -extract StartInterval raw "$PLIST")" "1800" "StartInterval is 1800"
assert_eq "$(plutil -extract RunAtLoad raw "$PLIST")" "true" "RunAtLoad true"
assert_eq "$(plutil -extract ProgramArguments.0 raw "$PLIST")" "/bin/bash" "runs /bin/bash"
wsh="$(plutil -extract ProgramArguments.1 raw "$PLIST")"
case "$wsh" in /*/skill-regression-watcher/watcher.sh) assert_pass "watcher.sh path is absolute" ;; *) assert_fail "watcher.sh path ($wsh)" ;; esac
if [ -f "$wsh" ]; then assert_pass "watcher.sh exists at that path"; else assert_fail "watcher.sh missing"; fi
assert_contains "$(plutil -extract EnvironmentVariables.PATH raw "$PLIST")" "/opt/homebrew/bin" "PATH has homebrew"
assert_eq "$(plutil -extract EnvironmentVariables.HOME raw "$PLIST")" "$HOME" "HOME set"
assert_eq "$(plutil -extract EnvironmentVariables.SKILL_REGRESSION_WATCHER_HOME raw "$PLIST")" "$TMP/state" "state home carried into job env"
assert_eq "$(plutil -extract StandardOutPath raw "$PLIST")" "$TMP/state/launchd.out.log" "stdout log path"
assert_eq "$(plutil -extract StandardErrorPath raw "$PLIST")" "$TMP/state/launchd.err.log" "stderr log path"
if [ -d "$TMP/state" ]; then assert_pass "state dir created"; else assert_fail "state dir missing"; fi
if [ ! -e "$PLIST.tmp" ]; then assert_pass "no leftover .tmp"; else assert_fail "leftover .tmp"; fi
calls=$(cat "$FAKE_LOG")
assert_contains "$calls" "bootout gui/$UID_N/$LABEL" "stale job booted out first"
assert_contains "$calls" "bootstrap gui/$UID_N $PLIST" "launchctl bootstrap called with gui domain"

echo "status"
out=$(bash "$SCRIPT" status 2>&1); rc=$?
assert_eq "$rc" "0" "status exits 0 when loaded"
assert_contains "$out" "present" "status reports plist present"
assert_contains "$out" "state = running" "status shows job"
assert_contains "$(cat "$FAKE_LOG")" "print gui/$UID_N/$LABEL" "status uses launchctl print"

echo "install failure paths"
rm -f "$PLIST"; : > "$FAKE_LOG"
out=$(FAKE_BOOTSTRAP_FAIL=1 bash "$SCRIPT" install 2>&1); rc=$?
assert_eq "$rc" "1" "install exits 1 when bootstrap fails"
assert_contains "$out" "launchctl bootstrap failed" "bootstrap failure message"

echo "label override"
out=$(SKILL_REGRESSION_WATCHER_LABEL=local.test-label bash "$SCRIPT" install 2>&1); rc=$?
assert_eq "$rc" "0" "install with label override exits 0"
if [ -f "$TMP/agents/local.test-label.plist" ]; then assert_pass "plist named by label"; else assert_fail "label plist missing"; fi
assert_contains "$(cat "$FAKE_LOG")" "bootstrap gui/$UID_N $TMP/agents/local.test-label.plist" "bootstrap uses overridden label"
SKILL_REGRESSION_WATCHER_LABEL=local.test-label bash "$SCRIPT" uninstall >/dev/null 2>&1
if [ ! -e "$TMP/agents/local.test-label.plist" ]; then assert_pass "override plist removed"; else assert_fail "override plist remains"; fi

echo "uninstall"
bash "$SCRIPT" install >/dev/null 2>&1
echo keep > "$TMP/state/state.json"
: > "$FAKE_LOG"
out=$(bash "$SCRIPT" uninstall 2>&1); rc=$?
assert_eq "$rc" "0" "uninstall exits 0"
if [ ! -e "$PLIST" ]; then assert_pass "plist removed"; else assert_fail "plist still present"; fi
assert_contains "$(cat "$FAKE_LOG")" "bootout gui/$UID_N/$LABEL" "launchctl bootout called"
assert_eq "$(cat "$TMP/state/state.json")" "keep" "state dir untouched"
out=$(bash "$SCRIPT" status 2>&1); rc=$?
assert_eq "$rc" "1" "status fails after uninstall"
bash "$SCRIPT" uninstall >/dev/null 2>&1; assert_eq "$?" "0" "uninstall idempotent"

echo "render-plist.py"
R="$SCRIPTS_DIR/skill-regression-watcher/render-plist.py"
python3 "$R" 'lbl&x' '/w/a&b.sh' 5 "$TMP/s<>" > "$TMP/r.plist"; rc=$?
assert_eq "$rc" "0" "render exits 0"
assert_eq "$(plutil -lint "$TMP/r.plist" >/dev/null 2>&1; echo $?)" "0" "XML-special chars escaped, plist valid"
assert_eq "$(plutil -extract Label raw "$TMP/r.plist")" "lbl&x" "label round-trips"
assert_eq "$(plutil -extract ProgramArguments.1 raw "$TMP/r.plist")" "/w/a&b.sh" "watcher path round-trips"
assert_eq "$(plutil -extract StartInterval raw "$TMP/r.plist")" "300" "minutes converted to seconds"
if grep -q '@[A-Z_]*@' "$TMP/r.plist"; then assert_fail "unreplaced placeholder"; else assert_pass "no unreplaced placeholders"; fi
SKILL_REGRESSION_WATCHER_HOME= python3 "$R" l /w 1 /s > "$TMP/r2.plist"
if grep -q SKILL_REGRESSION_WATCHER_HOME "$TMP/r2.plist"; then assert_fail "empty env var carried"; else assert_pass "unset carried vars omitted"; fi
SKILL_REGRESSION_WATCHER_REPO=/r/p python3 "$R" l /w 1 /s > "$TMP/r3.plist"
assert_eq "$(plutil -extract EnvironmentVariables.SKILL_REGRESSION_WATCHER_REPO raw "$TMP/r3.plist")" "/r/p" "REPO carried"
python3 "$R" l /w 1 >/dev/null 2>&1; if [ $? -ne 0 ]; then assert_pass "wrong arg count fails"; else assert_fail "wrong arg count passed"; fi

echo; echo "Results: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
