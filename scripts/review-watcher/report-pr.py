#!/usr/bin/env python3
"""Show a PR link in the cmux sidebar for the calling pane.

Usage: report-pr.py <PR number> <PR url>

cmux's shell integration only reports a PR when a pane's shell prompt sits on a
branch with an open PR (`gh pr view`). A detached review worktree has no branch,
and the Claude pane never reaches a prompt, so review workspaces often had no
link. review-open runs this first in the Claude pane's command, and the
pr-code-review skill runs it once it knows the PR. It sends the same `report_pr`
line the shell integration sends, for that pane.

The pane's first prompt (bounced to the main clone, on main) starts a cmux PR
probe that sends `clear_pr` a second or two later, after this script's first
send. So after the first send this script sends the line again after each delay
in CMUX_REPORT_PR_RESEND (seconds, comma-separated, default "2,6,20"; empty
sends once and exits at once). The Claude pane never returns to a prompt, so
nothing clears it after.

Process ancestry (do not detach): cmux runs its socket in `cmuxOnly` mode. It
walks the connecting peer's ppid chain and must reach the cmux process, or it
replies "ERROR: Access denied" and drops the line. A child that outlives its
parent (Popen, start_new_session, a double fork) is reparented to launchd
(ppid 1) and every line it sends is denied. So the resend loop runs in this
process, and the caller keeps it a child of the pane shell by backgrounding it
there (zsh `&!` in reviews.sh). Callers that run after the first-prompt clear
(the pr-code-review skill) set CMUX_REPORT_PR_RESEND= so they send once and
return at once.

Uses CMUX_SOCKET_PATH, CMUX_TAB_ID and CMUX_PANEL_ID (set in every cmux pane).
Never fails: a missing env var or dead socket exits 0 silently, so the review
always resumes.
"""
import os
import socket
import sys
import time

TIMEOUT_SECONDS = 1
DEFAULT_RESEND = "2,6,20"


def payload(number, url, tab, panel):
    return f"report_pr {number} {url} --state=open --tab={tab} --panel={panel}\n"


def send(sock_path, line):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(TIMEOUT_SECONDS)
            s.connect(sock_path)
            s.sendall(line.encode())
    except OSError:
        pass


def resend_delays():
    raw = os.environ.get("CMUX_REPORT_PR_RESEND", DEFAULT_RESEND)
    delays = []
    for part in raw.split(","):
        try:
            delays.append(float(part))
        except ValueError:
            continue
    return sorted(d for d in delays if d >= 0)


def resend_loop(sock_path, line, delays):
    start = time.monotonic()
    for d in delays:
        time.sleep(max(0.0, start + d - time.monotonic()))
        send(sock_path, line)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print("usage: report-pr.py <PR number> <PR url>", file=sys.stderr)
        return 2
    sock_path = os.environ.get("CMUX_SOCKET_PATH")
    tab = os.environ.get("CMUX_TAB_ID")
    panel = os.environ.get("CMUX_PANEL_ID")
    if not (sock_path and tab and panel):
        return 0
    line = payload(argv[0], argv[1], tab, panel)
    send(sock_path, line)
    resend_loop(sock_path, line, resend_delays())
    return 0


if __name__ == "__main__":
    sys.exit(main())
