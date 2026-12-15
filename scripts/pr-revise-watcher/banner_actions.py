#!/usr/bin/env python3
"""Clickable pr-revise banner via alerter. alerts._send() runs it detached.

  banner_actions.py --title T --message M [--command CMD] [--pr N]

alerter blocks until the user acts. A click on the body or the "Open PR" option runs CMD (a
shell command that opens a cmux workspace in the PR worktree running /pr-revise <PR>). Without
--command (what alert_kit.banner(SPEC, ..., actionable=True) builds) the click brings the
watcher workspace forward, as a plain banner click does.

With --pr [--repo R] a click does not run CMD: it runs outside cmux, where the cmux socket
refuses connections. It queues an open request (watcher-core/open_request_kit) that the
Revise Queue pane takes within a second and opens through runs_view.open_packet, then brings
cmux forward. A failed step is appended to CLICK_LOG, never swallowed. Later, close and
timeout do nothing. Exit 0 = alert shown, 127 = alerter not installed.
Test hooks: PR_REVISE_WATCHER_ALERTER (alerter binary), PR_REVISE_WATCHER_OPEN_APP (command
run instead of `open -a cmux`).
"""
import argparse
import os
import subprocess
import sys
import time

import alerts
import alert_kit
import config
import open_request_kit

ACTIONS = ("Open PR",)
CLICK_ANSWERS = ("@CONTENTCLICKED", "@ACTIONCLICKED") + ACTIONS
TIMEOUT_SECONDS = 4 * 60 * 60
CLICK_LOG = os.path.join(config.STATE_DIR, "click-errors.log")


def log_failure(text):
    """Append one line to CLICK_LOG. Best effort: logging must not fail the click."""
    try:
        os.makedirs(os.path.dirname(CLICK_LOG), exist_ok=True)
        with open(CLICK_LOG, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {text}\n")
    except OSError:
        pass


def run_logged(command):
    """Run a shell command; log a nonzero exit, a launch failure or its stderr."""
    try:
        r = subprocess.run(["sh", "-c", command], capture_output=True, text=True)
    except OSError as exc:
        log_failure(f"click command failed to start ({exc}): {command}")
        return
    if r.returncode != 0:
        log_failure(f"click command exited {r.returncode} ({(r.stderr or r.stdout).strip()}): {command}")


def queue_open(pr, repo=None):
    """Queue an open request for the pane and bring cmux forward."""
    try:
        open_request_kit.add(config.STATE_DIR, alerts.request_selection(pr, repo))
    except OSError as exc:
        log_failure(f"could not queue open request for #{pr} ({exc})")
        return
    app = os.environ.get("PR_REVISE_WATCHER_OPEN_APP") or "open -a cmux"
    run_logged(app)


def main(argv=None):
    p = argparse.ArgumentParser(description="pr-revise banner; a click opens the PR in cmux")
    p.add_argument("--title", required=True)
    p.add_argument("--message", required=True)
    p.add_argument("--command")
    p.add_argument("--pr", type=int)  # a click queues an open request for this PR
    p.add_argument("--repo")
    args = p.parse_args(argv)
    alerter = alert_kit.alerter_bin(alerts.SPEC)
    if not alerter:
        print("banner_actions: alerter not installed", file=sys.stderr)
        return 127
    # alerter replaces a banner in the same group, so a shared group loses one PR's banner to the next.
    group = f"{alerts.SPEC.group}-{args.pr or args.title}"
    r = subprocess.run([alerter, "--title", args.title, "--message", args.message,
                        "--group", group, "--actions", ",".join(ACTIONS),
                        "--close-label", "Later", "--timeout", str(TIMEOUT_SECONDS)],
                       capture_output=True, text=True)
    answer = r.stdout.strip()
    if answer in CLICK_ANSWERS:
        if args.pr:
            queue_open(args.pr, args.repo)
        else:
            run_logged(args.command or alert_kit.click_command(
                alerts.SPEC, alert_kit.find_workspace(alerts.SPEC)))
    print(answer)
    return 0


if __name__ == "__main__":
    sys.exit(main())
