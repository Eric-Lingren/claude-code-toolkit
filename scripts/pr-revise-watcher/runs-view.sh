#!/usr/bin/env bash
# Pane body of the Revise Queue cmux workspace. Redraws runs_view.py every 30 seconds and reads
# one typed line in between (Enter or 1-9 opens a ready packet, ? shows help). Each redraw and
# each pick runs fresh python, so a code change shows up without restarting the pane.
# Every second it also takes open requests queued by a clicked banner (the click runs outside
# cmux and cannot open the workspace itself), opens them and redraws with the result.
HERE="$(cd "$(dirname "$0")" && pwd)"
REFRESH="${PR_REVISE_RUNS_VIEW_REFRESH_SECONDS:-30}"
POLL="${PR_REVISE_RUNS_VIEW_POLL_SECONDS:-1}"
msg=""
# Tell workspace.ensure() this view is alive (pid + start time). Best effort.
python3 "$HERE/../watcher-core/view_restart.py" write "$(python3 "$HERE/config.py" show VIEW_PID_FILE | tr -d '"')" $$ 2>/dev/null
while true; do
  clear
  python3 "$HERE/runs_view.py" --message "$msg"
  printf '\n> '
  msg=""
  waited=0
  while [ "$waited" -lt "$REFRESH" ]; do
    if IFS= read -r -t "$POLL" line; then
      msg="$(python3 "$HERE/runs_view.py" --pick "$line" 2>&1)"
      break
    elif [ $? -le 128 ]; then
      sleep "$POLL"  # stdin closed (not a timeout): just keep polling
    fi
    waited=$((waited + POLL))
    taken="$(python3 "$HERE/runs_view.py" --take-requests 2>&1)"
    if [ -n "$taken" ]; then
      msg="$taken"
      break
    fi
  done
done
