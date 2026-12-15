#!/usr/bin/env python3
"""Alert plumbing for the watchers: cmux calls, sidebar pill, banners, dedup state.

What to announce and when is each watcher's own policy. This is the machinery under it.
Every cmux call runs under a short timeout and never raises: a dead socket must not
fail a tick. A watcher describes itself with an AlertSpec.

  cmux(spec, *args)                      stdout of a cmux command, None on any failure
  workspace_titled(title, listing)       ref of the workspace whose line carries title
  find_workspace(spec)                   the watcher's workspace (current or legacy title)
  set_pill_count(spec, n, label, ws)     `n <label>` status on the workspace, cleared at 0
  update_pill(spec, entries, workspace)  `n ready` pill from the entries in spec.ready_states
  click_command(spec, workspace)         shell command a plain banner click runs
  banner(spec, title, message, ...)      alerter banner with actions when installed,
                                         else a plain notify banner
  timeout_message(label, ...)            the loud "hit the N-minute limit" text
  timeout_alert(spec, label, ...)        banner for a timeout, step and finished optional
  load_dedup / save_dedup                ids already announced, kept in the state dir

Test hooks (env), spelled with the watcher's prefix: <PREFIX>_CMUX, <PREFIX>_NOTIFY,
<PREFIX>_ALERTER swap the binaries (<PREFIX>_ALERTER="" means no alerter).
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass

CMUX_FALLBACK = "/Applications/cmux.app/Contents/Resources/bin/cmux"
ALERTER_FALLBACK = "/opt/homebrew/bin/alerter"


@dataclass(frozen=True)
class AlertSpec:
    env_prefix: str          # test-hook prefix, e.g. MY_WATCHER
    workspace_title: str     # title of the watcher's pinned cmux workspace
    group: str               # banner group (a new banner replaces the previous one)
    pill_key: str            # cmux status key
    pill_icon: str
    pill_color: str
    ready_states: tuple      # queue states the pill counts
    notify_default: str      # notify.sh path
    banner_actions: str      # script alerts.banner runs detached for actionable banners
    legacy_workspace_titles: tuple = ()
    cmux_timeout: float = 3
    notify_timeout: float = 10

    def env(self, suffix):
        return os.environ.get(f"{self.env_prefix}_{suffix}")


def cmux_bin(spec):
    override = spec.env("CMUX")
    if override:
        return override
    return shutil.which("cmux") or (CMUX_FALLBACK if os.path.exists(CMUX_FALLBACK) else None)


def alerter_bin(spec):
    var = f"{spec.env_prefix}_ALERTER"
    if var in os.environ:
        return os.environ[var] or None
    return shutil.which("alerter") or (ALERTER_FALLBACK if os.path.exists(ALERTER_FALLBACK) else None)


def notify_bin(spec):
    return spec.env("NOTIFY") or spec.notify_default


def cmux(spec, *args):
    """Run a cmux command. Returns stdout, or None on any failure or timeout."""
    binary = cmux_bin(spec)
    if not binary:
        return None
    try:
        proc = subprocess.run([binary, *args], capture_output=True, text=True,
                              timeout=spec.cmux_timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def workspace_titled(title, listing):
    """Ref of the first workspace in a `cmux list-workspaces` listing whose line has title."""
    for line in (listing or "").splitlines():
        if title in line:
            m = re.search(r"workspace:\d+", line)
            if m:
                return m.group(0)
    return None


def find_workspace(spec):
    """The watcher workspace, matched by its current title or a legacy one."""
    out = cmux(spec, "list-workspaces")
    for title in (spec.workspace_title,) + tuple(spec.legacy_workspace_titles):
        ws = workspace_titled(title, out)
        if ws:
            return ws
    return None


def set_pill_count(spec, count, label, workspace=None):
    """`<count> <label>` status on the workspace, cleared at 0. Returns the count."""
    ws = workspace or find_workspace(spec)
    if not ws:
        return count
    if count:
        cmux(spec, "set-status", spec.pill_key, f"{count} {label}", "--icon", spec.pill_icon,
             "--color", spec.pill_color, "--workspace", ws)
    else:
        cmux(spec, "clear-status", spec.pill_key, "--workspace", ws)
    return count


def update_pill(spec, entries, workspace=None):
    count = sum(1 for e in entries if e["state"] in spec.ready_states)
    return set_pill_count(spec, count, "ready", workspace)


def click_command(spec, workspace):
    cmd = "open -a cmux"
    binary = cmux_bin(spec)
    if workspace and binary:
        cmd += f" && {shlex.quote(binary)} select-workspace --workspace {shlex.quote(workspace)}"
    return cmd


def banner(spec, title, message, workspace, actionable=False, pr=None):
    """actionable: alerter banner with Options actions; open targets pr (None = oldest ready)."""
    if actionable and alerter_bin(spec):
        args = [sys.executable, spec.banner_actions, "--title", title, "--message", message]
        if pr is not None:
            args += ["--pr", str(pr)]
        try:
            # alerter blocks until the user acts. Own session: launchd kills the
            # job's process group when the tick exits.
            subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return
        except OSError:
            pass
    try:
        subprocess.run([notify_bin(spec), "--title", title, "--message", message,
                        "--group", spec.group, "--execute", click_command(spec, workspace)],
                       capture_output=True, text=True, timeout=spec.notify_timeout)
    except (OSError, subprocess.SubprocessError):
        pass


def timeout_message(label, limit_minutes, step=None, finished=None):
    """Alert text for a run killed at its limit. step and finished are optional: a watcher
    without those concepts leaves them out and the sentence just ends sooner."""
    text = f"{label} hit the {limit_minutes:g}-minute limit. Limit may be too tight."
    if step:
        text += f" Step running: {step}."
    if finished is not None:
        text += f" Comments finished: {finished}."
    return text


def timeout_alert(spec, label, limit_minutes, workspace, step=None, finished=None):
    """Own banner for a timeout (never the generic failure one). Returns the message."""
    message = timeout_message(label, limit_minutes, step, finished)
    banner(spec, "Run hit its time limit", message, workspace)
    return message


# --- dedup state -------------------------------------------------------------


def dedup_path(state_dir):
    return os.path.join(state_dir, "alerts.json")


DEDUP_MAX_IDS = 500  # newest ids kept per kind; far above any live request count


def _recent_ids(value):
    """A list of ids capped to the newest DEDUP_MAX_IDS; any non-list reads as empty."""
    if not isinstance(value, list):
        return []
    return value[-DEDUP_MAX_IDS:]


def load_dedup(state_dir, kinds=("ready", "failed")):
    """Request ids already announced, per kind. Missing, unreadable or wrong-shaped file reads as empty."""
    try:
        with open(dedup_path(state_dir), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        data = {}
    return {k: _recent_ids(data.get(k)) for k in kinds}


def save_dedup(state_dir, state):
    os.makedirs(state_dir, exist_ok=True)
    tmp = dedup_path(state_dir) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({k: _recent_ids(v) for k, v in state.items()}, fh)
    os.replace(tmp, dedup_path(state_dir))
