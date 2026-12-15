#!/usr/bin/env python3
"""Ensure the pinned "🐝 Revise Queue" cmux workspace exists (shows runs in progress).

ensure()  (called by .cmux-startup.sh at cmux launch, the revise-queue alias, and by
runs_view.py on each redraw)
  - missing: `cmux new-workspace --command <runs-view.sh>`, rename, pin, place.
    Only when create=True (startup). The view passes create=False: its pane starts before the
    rename lands, so it would see no title and spawn a duplicate, whose pane would do the same.
    A failed rename closes the new workspace for the same reason.
  - present under a legacy title ("Revise Inbox", "PR Revise Watcher"): rename it first.
  - present but out of place: move it back and re-pin.
  - in place: no-op.
  - present but its view process is gone (cmux restored the workspace as a plain shell):
    type the view command into it with `cmux send` + `send-key Return`, so the pin and
    sidebar slot are kept. Returns "restarted". Only when restart=True, which defaults to
    create. The view's redraw (create=False) never restarts, or views would respawn from
    inside themselves; the watcher tick passes restart=False too. The view records itself
    in config.VIEW_PID_FILE (see view_restart.py).
Place is directly after the "Review Queue" workspace when there is one, else the top.
The review watcher claims index 0; sitting after it keeps the two from swapping every redraw.
If the cmux socket is unreachable (launchd's tick) every call returns None and ensure() does nothing.

CLI:  workspace.py ensure
"""
import os
import re
import sys

import config  # first: puts the shared core on sys.path
import alert_kit  # noqa: E402
import alerts  # noqa: E402
import view_restart  # noqa: E402  (watcher-core, on sys.path via config)

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS_VIEW = os.path.join(HERE, "runs-view.sh")
_REF = re.compile(r"workspace:\d+")


def _refs(listing):
    return [m.group(0) for m in (_REF.search(l) for l in listing.splitlines()) if m]


def _place(ws, anchor):
    if anchor:
        alert_kit.cmux(alerts.SPEC, "reorder-workspace", "--workspace", ws, "--after", anchor)
    else:
        alert_kit.cmux(alerts.SPEC, "reorder-workspace", "--workspace", ws, "--index", "0")
    alert_kit.cmux(alerts.SPEC, "workspace-action", "--action", "pin", "--workspace", ws)


def _restart_if_dead(ws):
    """Start the view in ws when its process is gone. True only if it was started."""
    if view_restart.running(config.VIEW_PID_FILE):
        return False
    return view_restart.restart(lambda *a: alert_kit.cmux(alerts.SPEC, *a), ws, RUNS_VIEW)


def ensure(create=True, restart=None):
    """Returns "noop", "created", "moved", "restarted", "missing" or "unreachable"."""
    restart = create if restart is None else restart
    listing = alert_kit.cmux(alerts.SPEC, "list-workspaces")
    if listing is None:
        return "unreachable"
    anchor = alert_kit.workspace_titled(config.ANCHOR_WORKSPACE_TITLE, listing)
    ws = alert_kit.workspace_titled(config.WORKSPACE_TITLE, listing)
    if not ws:
        for legacy in config.LEGACY_WORKSPACE_TITLES:
            ws = alert_kit.workspace_titled(legacy, listing)
            if ws:
                alert_kit.cmux(alerts.SPEC, "rename-workspace", "--workspace", ws,
                               config.WORKSPACE_TITLE)
                break
    if ws:
        refs = _refs(listing)
        # in place: right after the anchor, or at the top (the anchor may sit just below us
        # for a moment until its own ensure moves it up)
        placed = refs.index(ws) == 0 or (anchor and refs.index(ws) == refs.index(anchor) + 1)
        if not placed:
            _place(ws, anchor)
        if restart and _restart_if_dead(ws):
            return "restarted"
        return "noop" if placed else "moved"
    if not create:
        return "missing"
    out = alert_kit.cmux(alerts.SPEC, "new-workspace", "--command", RUNS_VIEW)
    m = _REF.search(out or "")
    if not m:
        return "unreachable"
    ws = m.group(0)
    if alert_kit.cmux(alerts.SPEC, "rename-workspace", "--workspace", ws,
                      config.WORKSPACE_TITLE) is None:
        alert_kit.cmux(alerts.SPEC, "close-workspace", "--workspace", ws)
        return "unreachable"
    _place(ws, anchor)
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
