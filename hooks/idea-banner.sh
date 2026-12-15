#!/bin/bash
# SessionStart hook: surface ideas stuck in the outbox.
# Prints nothing when the outbox is empty. Never blocks (always exits 0).
# State dirs follow IDEA_OUTBOX_DIR / IDEA_PENDING_DIR (read by the scripts).
HERE="$(cd "$(dirname "$0")" && pwd)"
CAP="$HERE/../scripts/idea"

fmt_age() {
  local s=$1
  if [ "$s" -ge 86400 ]; then echo "$((s / 86400))d"
  elif [ "$s" -ge 3600 ]; then echo "$((s / 3600))h"
  elif [ "$s" -ge 60 ]; then echo "$((s / 60))m"
  else echo "${s}s"; fi
}

st="$("$CAP/outbox.sh" status 2>/dev/null)"
if [ -n "$st" ]; then
  n="$(echo "$st" | sed -n 's/^outbox: \([0-9]*\) queued.*/\1/p')"
  secs="$(echo "$st" | sed -n 's/.*oldest \([0-9]*\)s.*/\1/p')"
  err="$(echo "$st" | sed -n 's/.*last error: //p')"
  echo "⚠ ${n:-?} ideas stuck in outbox (oldest $(fmt_age "${secs:-0}")). Last error: ${err:-none}"
fi

exit 0
