#!/usr/bin/env python3
"""Ensure the pinned "🦉 Review Queue" cmux workspace exists at the top of the sidebar.

ensure()  (called by .cmux-startup.sh, the review-queue alias, each watcher tick, and the
queue view on each redraw)
  - missing: `cmux new-workspace --command <queue-view.sh>`, rename to Review Queue,
    pin, move to index 0. Only when create=True. The queue view passes create=False: a
    view running old code (or racing its own rename) would otherwise respawn the workspace
    every redraw after it is closed. A failed rename closes the new workspace.
  - present under a legacy title ("Review Watcher", "Reviews"): rename it first.
  - present but not first in `cmux list-workspaces`: move to index 0 and pin.
  - present and first: no-op.
  - present but its view process is gone (cmux restored the workspace as a plain shell):
    type the view command into it with `cmux send` + `send-key Return`, so the pin and
    sidebar slot are kept. Returns "restarted". Only when restart=True, which defaults to
    create. The view's redraw (create=False) never restarts, or views would respawn from
    inside themselves; the watcher tick passes restart=False too. The view records itself
    in config.VIEW_PID_FILE (see view_restart.py).
Reuses alerts.cmux (short timeout, never raises) and alerts.reviews_workspace. If the
socket is unreachable every call returns None and ensure() does nothing.

CLI:  workspace.py ensure
"""
import os
import re
import sys

import alerts
import config
import view_restart  # watcher-core, on sys.path via config

HERE = os.path.dirname(os.path.abspath(__file__))
QUEUE_VIEW = os.path.join(HERE, "queue-view.sh")
TITLE = alerts.WORKSPACE_TITLE
_REF = re.compile(r"workspace:\d+")


def _refs(listing):
    return [m.group(0) for m in (_REF.search(l) for l in listing.splitlines()) if m]


def _restart_if_dead(ws):
    """Start the view in ws when its process is gone. True only if it was started."""
    if view_restart.running(config.VIEW_PID_FILE):
        return False
    return view_restart.restart(alerts.cmux, ws, QUEUE_VIEW)


def ensure(create=True, restart=None):
    """Returns "noop", "created", "moved", "restarted", "missing" or "unreachable"."""
    restart = create if restart is None else restart
    listing = alerts.cmux("list-workspaces")
    if listing is None:
        return "unreachable"
    ws = alerts.workspace_titled(TITLE, listing)
    if not ws:
        for legacy in alerts.LEGACY_WORKSPACE_TITLES:
            ws = alerts.workspace_titled(legacy, listing)
            if ws:
                alerts.cmux("rename-workspace", "--workspace", ws, TITLE)
                break
    if ws:
        refs = _refs(listing)
        placed = bool(refs and refs[0] == ws)
        if not placed:
            alerts.cmux("reorder-workspace", "--workspace", ws, "--index", "0")
            alerts.cmux("workspace-action", "--action", "pin", "--workspace", ws)
        if restart and _restart_if_dead(ws):
            return "restarted"
        return "noop" if placed else "moved"
    if not create:
        return "missing"
    out = alerts.cmux("new-workspace", "--command", QUEUE_VIEW)
    if out is None:
        return "unreachable"
    m = _REF.search(out)
    if not m:
        return "unreachable"
    ws = m.group(0)
    if alerts.cmux("rename-workspace", "--workspace", ws, TITLE) is None:
        alerts.cmux("close-workspace", "--workspace", ws)
        return "unreachable"
    alerts.cmux("workspace-action", "--action", "pin", "--workspace", ws)
    alerts.cmux("reorder-workspace", "--workspace", ws, "--index", "0")
    return "created"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["ensure"]:
        print("usage: workspace.py ensure", file=sys.stderr)
        return 2
    print(ensure())
    return 0


if __name__ == "__main__":
    sys.exit(main())
