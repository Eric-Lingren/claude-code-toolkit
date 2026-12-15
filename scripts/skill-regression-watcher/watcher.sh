#!/usr/bin/env bash
# One tick of the skill-regression watcher. See watcher.py.
#
# Usage: watcher.sh | skip|skip-today|clear SKILL

HERE="$(cd "$(dirname "$0")" && pwd)"
exec python3 "$HERE/watcher.py" "$@"
