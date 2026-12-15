#!/bin/bash
# UserPromptSubmit hook: nudge the assistant to invoke the capture-idea skill when
# the prompt pairs a filing verb with the noun "idea" ("log idea", "capture an idea",
# "review ideas"). The noun routes, not the verb: "capture learning" or "capture a
# screenshot" never match.
# Exits 0 always. Stdout becomes context for the turn.

INPUT=$(cat)
PROMPT=$(echo "$INPUT" | jq -r '.prompt // ""' 2>/dev/null)
[ -z "$PROMPT" ] && exit 0

VERB='(capture|log|file|save|note|record|add|jot([[:space:]]+down)?)'
DET='((an?|the|that|this|new|my)[[:space:]]+){0,2}'
PATTERN="(^|[^[:alnum:]-])(${VERB}[[:space:]]+${DET}ideas?|(review|flush|import)[[:space:]]+ideas)([^[:alnum:]-]|\$)"
if echo "$PROMPT" | grep -iqE "$PATTERN"; then
  echo "[idea-phrase] The user used an idea phrase. Invoke the capture-idea skill (Skill name 'capture-idea') to file this idea as a GitHub issue."
fi
exit 0
