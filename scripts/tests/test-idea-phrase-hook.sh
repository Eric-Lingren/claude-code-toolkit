#!/usr/bin/env bash
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
H="$HERE/../../hooks/idea-phrase.sh"
fail=0
run() { jq -n --arg p "$1" '{prompt:$p}' | bash "$H"; }

pos=("capture idea" "log idea" "file idea" "save idea" "note idea" "record idea" "jot down idea"
  "capture an idea" "log a new idea" "please capture idea: dark mode" "CAPTURE IDEA in login" "Log   Idea"
  "save that idea" "add ideas" "review ideas" "flush ideas" "import ideas")
neg=("capture a screenshot" "capture the output" "capture" "capture learning" "log learning" "capture fix"
  "capture bug" "capture that" "file that issue" "the idea is good" "I have an idea" "recapture ideas"
  "run file-idea.sh" "log idea-scan output" "")
for p in "${pos[@]}"; do
  out="$(run "$p")"
  if echo "$out" | grep -q "capture-idea skill"; then echo "ok: fires: $p"; else echo "FAIL: fires: $p"; fail=1; fi
done
for p in "${neg[@]}"; do
  out="$(run "$p")"
  if [ -z "$out" ]; then echo "ok: silent: $p"; else echo "FAIL: silent: $p"; fail=1; fi
done
exit $fail
