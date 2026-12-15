#!/usr/bin/env bash
# launchd job that runs watcher.sh every CHECK_INTERVAL_MINUTES. Touches only this watcher's
# own job (local.pr-revise-watcher); the review watcher's job and files are never read or changed.
#
# Usage: launchd.sh install|uninstall|status|probe
#   install    render plist, bootstrap it, then run the hook probe once (hook-probe.sh)
#   uninstall  bootout + remove this plist (state dir, events and packet index are never touched)
#   status     launchctl print for the job, plus plist and log paths
#   probe      run the hook probe now (needs the real claude binary)
#
# Env overrides (tests): PR_REVISE_WATCHER_LAUNCHCTL, PR_REVISE_WATCHER_LAUNCH_AGENTS_DIR,
# PR_REVISE_WATCHER_LABEL, PR_REVISE_WATCHER_HOME (state dir), PR_REVISE_WATCHER_SKIP_PROBE=1.
# Without a passing probe record the watcher refuses to start runs (watcher.py).
set -uo pipefail

SELF="$0"
while [ -L "$SELF" ]; do
  t="$(readlink "$SELF")"; case "$t" in /*) SELF="$t" ;; *) SELF="$(dirname "$SELF")/$t" ;; esac
done
HERE="$(cd "$(dirname "$SELF")" && pwd -P)"

LAUNCHCTL="${PR_REVISE_WATCHER_LAUNCHCTL:-/bin/launchctl}"
LABEL="${PR_REVISE_WATCHER_LABEL:-local.pr-revise-watcher}"
AGENTS_DIR="${PR_REVISE_WATCHER_LAUNCH_AGENTS_DIR:-$HOME/Library/LaunchAgents}"
PLIST="$AGENTS_DIR/$LABEL.plist"
DOMAIN="gui/$(id -u)"

cfg() { python3 "$HERE/config.py" show "$1" | tr -d '"'; }

cmd_install() {
  local minutes state_dir
  minutes="$(cfg CHECK_INTERVAL_MINUTES)"; state_dir="$(cfg STATE_DIR)"
  mkdir -p "$AGENTS_DIR" "$state_dir" || return 1
  python3 "$HERE/render-plist.py" "$LABEL" "$HERE/watcher.sh" "$minutes" "$state_dir" > "$PLIST.tmp" || return 1
  if ! plutil -lint "$PLIST.tmp" >/dev/null; then echo "rendered plist is invalid" >&2; rm -f "$PLIST.tmp"; return 1; fi
  mv "$PLIST.tmp" "$PLIST"
  "$LAUNCHCTL" bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
  "$LAUNCHCTL" bootstrap "$DOMAIN" "$PLIST" || { echo "launchctl bootstrap failed" >&2; return 1; }
  echo "installed $LABEL ($PLIST), every ${minutes}m, logs in $state_dir"
  if [ "${PR_REVISE_WATCHER_SKIP_PROBE:-}" != "1" ]; then
    bash "$HERE/hook-probe.sh" || echo "warning: hook probe failed; the watcher will refuse to start runs" >&2
  fi
}

cmd_uninstall() {
  "$LAUNCHCTL" bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
  rm -f "$PLIST"
  echo "uninstalled $LABEL (state dir left intact: $(cfg STATE_DIR))"
}

cmd_status() {
  echo "plist: $PLIST $([ -f "$PLIST" ] && echo present || echo missing)"
  echo "logs:  $(cfg STATE_DIR)/launchd.out.log, launchd.err.log"
  if "$LAUNCHCTL" print "$DOMAIN/$LABEL"; then return 0; fi
  echo "not loaded: $LABEL" >&2
  return 1
}

case "${1:-}" in
  install) cmd_install ;;
  uninstall) cmd_uninstall ;;
  status) cmd_status ;;
  probe) bash "$HERE/hook-probe.sh" ;;
  *) echo "usage: launchd.sh install|uninstall|status|probe" >&2; exit 2 ;;
esac
