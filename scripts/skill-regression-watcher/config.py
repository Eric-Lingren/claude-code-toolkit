#!/usr/bin/env python3
"""Single config block for the skill-regression watcher.

CLI:  config.py show [key]   print the whole block as JSON, or one value.

Test hook: SKILL_REGRESSION_WATCHER_HOME relocates the state directory (state.json, logs);
SKILL_REGRESSION_WATCHER_REPO points at the repo whose git history decides what is due.
"""
import argparse
import json
import os
import sys

CORE_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "watcher-core"))
if CORE_DIR not in sys.path:
    sys.path.insert(0, CORE_DIR)

from watcher_identity import WatcherIdentity  # noqa: E402

IDENTITY = WatcherIdentity(
    name="skill-regression-watcher", label="local.skill-regression-watcher",
    worker_env_flag="SKILL_REGRESSION_WORKER",
)

STATE_DIR = IDENTITY.state_dir()
WORKSPACE_TITLE = "Regression Queue"
PILL_KEY = "skill-regression"
# Shared root: skills/improve-skill-benchmarks/runs/<skill>/ holds each skill's eval.json and run logs.
SHARED_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
# Skip and skip-today state. Lives only in this watcher's own state folder.
STATE_PATH = os.path.join(STATE_DIR, "state.json")
# Repo whose git history yields the due set (learnings-lane/regression_queue.py).
REPO = IDENTITY.env("REPO") or os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
QUEUE_SCRIPT = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "learnings-lane", "regression_queue.py"))
# launchd StartInterval: every 30 minutes, on any of the user's machines.
CHECK_INTERVAL_MINUTES = 30
# Gate: 5-minute load average must be under this fraction of the CPU cores.
MAX_LOAD_FRACTION = 0.5
# Gate: battery must be at least this percent, or the machine charging.
MIN_BATTERY_PERCENT = 30


def block():
    return {k: v for k, v in globals().items() if k.isupper() and not k.startswith("_")}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["show"])
    ap.add_argument("key", nargs="?")
    args = ap.parse_args(argv)
    data = block()
    print(json.dumps(data[args.key] if args.key else data, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
