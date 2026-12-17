#!/usr/bin/env bash
# One tick of the PR review watcher. See watcher.py for the tick order.
#
# Usage: watcher.sh [--once] [--dry-run]
# Silent no-op outside ACTIVE_WINDOW / ACTIVE_WEEKDAYS (watcher-settings/watcher_hours.py).

HERE="$(cd "$(dirname "$0")" && pwd)"
exec python3 "$HERE/watcher.py" "$@"
