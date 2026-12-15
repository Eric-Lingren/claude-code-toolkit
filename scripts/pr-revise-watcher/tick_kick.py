#!/usr/bin/env python3
"""Start one watcher tick right after a worker finishes, instead of waiting for the next interval.

  tick_kick.py --after-pid PID    wait for PID to exit, then kickstart the watcher's launchd job

The tick stays the only writer of state.json and notify_once stays the only banner path: this
module never reads or writes watcher state and never posts a banner. It only asks launchd to run
the normal tick now, so active hours, the probe gate and the finish logic apply exactly as on a
scheduled tick. `launchctl kickstart gui/<uid>/<label>` runs without -k: a tick that is already
running is left alone (that tick, or the next scheduled one, picks the finished run up).

A tick only closes a run whose worker is dead, so the kick is sent from a detached process that
waits for the worker's pid to go away first. Every failure here is swallowed (logged to
<STATE_DIR>/tick-kick.log): a failed kick never fails the run, the regular tick still catches it.

Env hooks (tests): PR_REVISE_WATCHER_LAUNCHCTL (binary), PR_REVISE_WATCHER_LABEL,
PR_REVISE_WATCHER_KICK_WAIT_SECONDS (how long to wait for the worker to exit, default 30).
"""
import argparse
import os
import subprocess
import sys
import time

import config  # first: puts the shared core on sys.path
import run_supervision  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
KICK_TIMEOUT_SECONDS = 15
DEFAULT_WAIT_SECONDS = 30.0


def launchctl_bin():
    return config.IDENTITY.env("LAUNCHCTL", "/bin/launchctl")


def wait_seconds():
    try:
        return max(0.0, float(config.IDENTITY.env("KICK_WAIT_SECONDS", DEFAULT_WAIT_SECONDS)))
    except ValueError:
        return DEFAULT_WAIT_SECONDS


def _log(msg):
    try:
        os.makedirs(config.STATE_DIR, exist_ok=True)
        with open(os.path.join(config.STATE_DIR, "tick-kick.log"), "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}\n")
    except OSError:
        pass


def kick():
    """Ask launchd to run one tick now. True when launchctl accepted it; never raises."""
    target = f"gui/{os.getuid()}/{config.IDENTITY.resolved_label()}"
    try:
        res = subprocess.run([launchctl_bin(), "kickstart", target], capture_output=True, text=True,
                             timeout=KICK_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        _log(f"kickstart {target} failed: {exc}")
        return False
    if res.returncode != 0:
        _log(f"kickstart {target} exit {res.returncode}: {(res.stderr or res.stdout).strip()[:200]}")
        return False
    return True


def kick_after(pid, wait=None):
    """Wait (up to `wait` seconds) for pid to exit, then kick. A worker that outlives the wait is
    kicked anyway: the tick leaves a live worker alone and the next regular tick closes it."""
    deadline = time.monotonic() + (wait_seconds() if wait is None else wait)
    while pid and run_supervision.pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return kick()


def spawn_after(pid=None):
    """From the end of a worker: start the detached kicker and return at once. Never raises."""
    try:
        subprocess.Popen([sys.executable, os.path.join(HERE, "tick_kick.py"), "--after-pid",
                          str(pid or os.getpid())],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return True
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        _log(f"could not start the kicker: {exc}")
        return False


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--after-pid", type=int, required=True)
    args = ap.parse_args(argv)
    try:
        kick_after(args.after_pid)
    except Exception as exc:  # a failed kick never matters
        _log(f"kick failed: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
