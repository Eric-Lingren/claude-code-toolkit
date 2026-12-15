#!/usr/bin/env python3
"""Live queue view for the Review Queue cmux workspace.

Every QUEUE_VIEW_REFRESH_SECONDS: list each queue entry (PR, repo, title, state
queued/running/ready/reminded, office-minute wait), oldest first, then refresh the
cmux pill. The screen is only cleared and redrawn when that text changed, so a
half-typed command is not wiped for nothing. A "Next:" line says whether to wait
or run review-open. Runs inside cmux, where the socket is reachable even when
launchd cannot reach it.

Between refreshes it reads typed lines and runs the review commands only:
review-open [PR], review-restore PR, review-rerun PR, review-dismiss PR and
review-help (the plain `reviews` listing would repeat the view). `x<n>` (or `x <n>`)
dismisses ready row n. review-queue-restart re-execs the view in place, so code
changes load without leaving the pane. They run through reviews.sh with
REVIEW_WATCHER_PANE=1, so review-open opens the review in its own workspace and
never in this pane. Their output shows under the queue until the next command;
an empty line clears it. Anything else is refused.

It also polls open_requests every POLL_SECONDS: a click on a review banner
lands here and runs as review-open [PR], since only processes inside cmux can
open the review workspace.

  queue_view.py          loop forever
  queue_view.py --once   render once (no clear), update the pill, exit
"""
import os
import select
import subprocess
import sys
import time

import alerts
import workspace
import config
import events
import open_requests
import view_kit  # noqa: E402  (watcher-core, on sys.path via config)
import view_restart  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
REVIEWS_SH = os.path.join(HERE, "reviews.sh")
POLL_SECONDS = 1
SHOWN = ("queued", "running", "ready", "reminded")
READY = ("ready", "reminded")
HINT_READY = ("Next: press Enter to open the oldest ready review, or type its number and Enter. "
              "It opens in its own workspace.")
HINT_WAIT = "The review runs headless and a banner fires when it is ready."
CHECKS = (f"The watcher checks for review requests every {config.CHECK_INTERVAL_MINUTES} minutes "
              f"during office hours.")
HELP = ("Shortcuts: Enter (oldest ready), 1-9 (ready row by number), x1-x9 (dismiss that row), "
        "? (help).")
REFUSED = ("Only Enter, a ready number, x and a ready number, review-open [<pr#>], "
           "review-restore <pr#>, review-rerun <pr#>, review-dismiss <pr#>, review-queue-restart "
           "and review-help run here. Use another terminal for anything else.")
RESTART = ("review-queue-restart", "restart")
MAX_PICK = view_kit.MAX_PICK
# typed command -> reviews.sh args (review-open may add a PR number; restore/rerun need one)
NEEDS_PR = ("review-restore", "review-rerun", "review-dismiss")
COMMANDS = {"review-open": ["open"], "review-restore": ["restore"], "review-rerun": ["rerun"],
            "review-dismiss": ["dismiss"],
            "review-help": ["help"],
            "help": ["help"], "h": ["help"], "?": ["help"]}


fmt_wait = view_kit.fmt_wait


def shown_rows(entries):
    return sorted((e for e in entries if e["state"] in SHOWN),
                  key=lambda e: events.parse_ts(e["requested_at"]))


def ready_rows(entries):
    """Ready rows, oldest first. Index i is pick number i + 1."""
    return [e for e in shown_rows(entries) if e["state"] in READY][:MAX_PICK]


HEADER = ("#", "AUTHOR", "PR", "STATE", "WAITED", "TITLE")
REREVIEW_TAG = "[re-review]"


def title_cell(e):
    title = e.get("title") or ""
    return f"{REREVIEW_TAG} {title}".rstrip() if e.get("rereview") else title


def table(rows, picks):
    """Author first (whose work it is), as a view_kit table."""
    return view_kit.table(HEADER, [
        (picks.get(id(e), ""), f"@{e['author']}" if e.get("author") else "", f"# {e['pr']}",
         e["state"], fmt_wait(e["wait_office_minutes"]), title_cell(e)) for e in rows])


def render(entries, message=""):
    rows = shown_rows(entries)
    picks = {id(e): n for n, e in enumerate(ready_rows(entries), 1)}
    lines = [alerts.WORKSPACE_TITLE, "", CHECKS, ""]
    lines += table(rows, picks)
    if any(e["state"] in READY for e in rows):
        hint = HINT_READY
    else:
        hint = HINT_WAIT if rows else None
    lines += ["", ""] + ([hint, ""] if hint else []) + [HELP]
    if message:
        lines += ["", message.rstrip()]
    return "\n".join(lines)


def parse(line):
    """reviews.sh args for a typed line, or None if refused."""
    words = line.split()
    if not words or words[0] not in COMMANDS:
        return None
    args, rest = list(COMMANDS[words[0]]), words[1:]
    if not rest:
        return None if words[0] in NEEDS_PR else args
    if words[0] in ("review-open",) + NEEDS_PR and len(rest) == 1 and rest[0].lstrip("#").isdigit():
        return args + [rest[0].lstrip("#")]
    return None


def shortcut(line, entries):
    """Enter or a pick number -> "review-open <pr#>" for that ready row; x and a pick number
    -> "review-dismiss <pr#>"; else the line unchanged. None when the shortcut has no ready
    row behind it."""
    text = line.strip()
    verb = "review-open"
    if text[:1].lower() == "x" and text[1:].strip():
        verb, line = "review-dismiss", text[1:].strip()
    n = view_kit.pick_index(line)
    if n is None:
        return line if verb == "review-open" else text
    ready = ready_rows(entries)
    return f"{verb} {ready[n - 1]['pr']}" if n <= len(ready) else None


def run_command(line, entries=None):
    """Text to show under the queue for one typed line."""
    if entries is not None:
        picked = shortcut(line, entries)
        if picked is None:
            return (f"{line.strip()}: no ready review with that number." if line.strip()
                    else "No reviews ready yet.")
        line = picked
    if not line.strip():
        return ""
    args = parse(line)
    if args is None:
        return f"{line.strip()}: {REFUSED}"
    try:
        p = subprocess.run(["bash", REVIEWS_SH, *args], capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=60,
                           env=dict(os.environ, REVIEW_WATCHER_PANE="1"))
    except (OSError, subprocess.SubprocessError) as exc:
        return f"{line.strip()}: failed ({exc})"
    return (p.stdout + p.stderr).strip() or f"{line.strip()}: done"


def refresh(clear, message="", last=None):
    """Render; when clearing, redraw only if the text differs from last. Returns the text."""
    entries = events.reduce_events(events.read())
    text = render(entries, message)
    if not clear:
        print(text, flush=True)
    elif text != last:
        sys.stdout.write("\033[H\033[2J" + text + "\n\n> ")
        sys.stdout.flush()
    try:
        alerts.update_pill(entries)
    except Exception:
        pass
    # Inside cmux the socket is reachable (launchd's is not), so the view also
    # keeps the Review Queue workspace pinned at the top of the sidebar. It never
    # creates one (see workspace.py).
    try:
        workspace.ensure(create=False)
    except Exception:
        pass
    return text


class Input:
    """Typed lines from stdin with a timeout. After EOF it only waits out the timeout."""

    def __init__(self, stream):
        self.stream = stream
        self.open = True

    def read(self, timeout):
        if self.open:
            try:
                ready, _, _ = select.select([self.stream], [], [], timeout)
            except (OSError, ValueError):
                ready, self.open = [], False
            if not ready and self.open:
                return None
            if ready:
                line = self.stream.readline()
                if line:
                    return line
                self.open = False
        time.sleep(timeout)
        return None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--once" in argv:
        refresh(False)
        return 0
    try:
        view_restart.write(config.VIEW_PID_FILE)  # tells workspace.ensure() this view is alive
    except OSError:
        pass
    typed = Input(sys.stdin)
    message, last, due = "", None, 0.0
    while True:
        if time.monotonic() >= due:
            last = refresh(True, message, last)
            due = time.monotonic() + config.QUEUE_VIEW_REFRESH_SECONDS
        line = typed.read(POLL_SECONDS)
        if line is not None and line.strip() in RESTART:
            sys.stdout.write("\033[H\033[2J")
            sys.stdout.flush()
            os.execv(sys.executable, [sys.executable, os.path.abspath(__file__)])
        todo = [] if line is None else [line]
        todo += [f"review-open {sel}".strip() for sel in open_requests.take()]
        if todo:
            entries = events.reduce_events(events.read())
            message = "\n".join(m for m in (run_command(t, entries) for t in todo) if m)
            last, due = None, 0.0


if __name__ == "__main__":
    sys.exit(main())
