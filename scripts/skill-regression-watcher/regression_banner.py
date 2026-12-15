#!/usr/bin/env python3
"""Banner for the skill-regression watcher via alerter. regression_alerts.announce() runs it detached.

  regression_banner.py --title T --message M

Exactly three buttons: Run all, Skip, Skip today. Run all starts every skill that was prompted when the banner
was shown, one after another (the approval); Skip and Skip today record that in state.json. Closing or timing out does
nothing and starts nothing. Exit 0 = alert shown, 127 = alerter not installed.
Test hook: SKILL_REGRESSION_WATCHER_ALERTER.
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config  # noqa: E402,F401
import alert_kit  # noqa: E402
import regression_alerts as alerts  # noqa: E402
import watcher  # noqa: E402

TIMEOUT_SECONDS = 4 * 60 * 60


def handle(answer, skills, runner, now=None, state_path=None):
    """Apply a button answer to the prompted skills. Returns the skills acted on. Only the
    exact button labels act; every other answer (close, timeout, click) does nothing."""
    now = int(time.time()) if now is None else now
    if answer == "Run all":
        for s in skills:
            runner(s)
    elif answer in ("Skip", "Skip today"):
        for s in skills:
            watcher.set_skip(s, "skip" if answer == "Skip" else "skip-today", now, state_path)
    else:
        return []
    return list(skills)


def main(argv=None, runner=None):
    p = argparse.ArgumentParser(description="skill-regression banner")
    p.add_argument("--title", required=True)
    p.add_argument("--message", required=True)
    args = p.parse_args(argv)
    skills = sorted(watcher.load_state()["prompt"])  # the list the banner announced
    alerter = alert_kit.alerter_bin(alerts.SPEC)
    if not alerter:
        print("regression_banner: alerter not installed", file=sys.stderr)
        return 127
    r = subprocess.run([alerter, "--title", args.title, "--message", args.message,
                        "--group", alerts.SPEC.group, "--actions", ",".join(alerts.BUTTONS),
                        "--close-label", "Later", "--timeout", str(TIMEOUT_SECONDS)],
                       capture_output=True, text=True)
    answer = r.stdout.strip()
    if runner is None:
        import queue_view
        runner = queue_view.spawn_wait
    handle(answer, skills, runner)
    print(answer)
    return 0


if __name__ == "__main__":
    sys.exit(main())
