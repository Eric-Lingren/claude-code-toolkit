#!/usr/bin/env python3
"""Keep a queue view's pane honest across a cmux restart.

cmux restores a pinned workspace as a plain shell: the workspace exists, the view process
is gone. workspace.ensure() cannot tell from the sidebar alone, so each view records itself
in a pid file and ensure() asks whether that process is still alive.

  write(path, pid=None)   a view calls this when it starts: records "<pid> <start time>"
  running(path)           True only if that pid is alive AND has the recorded start time,
                          so a pid the OS reused for another process never counts
  view_open(path)         the watcher tick's mute gate: running(path), or True when
                          WATCHER_SKIP_VIEW_GATE=1 (test hook). Closing the queue pane
                          kills its view, so the tick stops polling, starting runs and
                          alerting on this machine until a view starts again (the next
                          cmux launch, or the watcher's queue alias)
  restart(cmux, ws, cmd)  types cmd into the workspace's first terminal surface with
                          `cmux send` + `send-key Return` (the way .cmux-startup.sh starts
                          Dev), so the workspace is not recreated and its pin and sidebar
                          slot are untouched. Returns True when both calls succeeded.

`cmux` is any callable (*args) -> stdout or None, e.g. alert_kit.cmux bound to a spec.

CLI (for the bash view loop):  view_restart.py write <path> [pid]
"""
import os
import re
import shlex
import sys

import proc_identity

_SURFACE = re.compile(r"surface:\d+")


def write(path, pid=None):
    pid = os.getpid() if pid is None else int(pid)
    start = proc_identity.process_start_time(pid)
    if not start:
        return False
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        f.write(f"{pid} {start}\n")
    os.replace(tmp, path)
    return True


def running(path):
    try:
        with open(path) as f:
            pid_text, _, start = f.read().strip().partition(" ")
        pid = int(pid_text)
    except (OSError, ValueError):
        return False
    return bool(start) and proc_identity.process_start_time(pid) == start


def view_open(path):
    return os.environ.get("WATCHER_SKIP_VIEW_GATE") == "1" or running(path)


def restart(cmux, ws, command_path):
    out = cmux("tree", "--workspace", ws)
    m = _SURFACE.search(out or "")
    target = ["--surface", m.group(0)] if m else ["--workspace", ws]
    if cmux("send", *target, shlex.quote(command_path)) is None:
        return False
    return cmux("send-key", *target, "Return") is not None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) not in (2, 3) or argv[0] != "write":
        print("usage: view_restart.py write <path> [pid]", file=sys.stderr)
        return 2
    return 0 if write(argv[1], *argv[2:]) else 1


if __name__ == "__main__":
    sys.exit(main())
