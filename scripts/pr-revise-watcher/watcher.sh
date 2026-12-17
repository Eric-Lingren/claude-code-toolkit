#!/usr/bin/env bash
# One tick of the pr-revise watcher. See watcher.py for the tick order.
#
# Usage: watcher.sh [--once] [--dry-run] [--open-window]
# Polling is gated by ACTIVE_WINDOW / ACTIVE_WEEKDAYS (watcher-settings/watcher_hours.py).

HERE="$(cd "$(dirname "$0")" && pwd)"
exec python3 "$HERE/watcher.py" "$@"
