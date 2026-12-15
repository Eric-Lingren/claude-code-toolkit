#!/usr/bin/env python3
"""One tick of the skill-regression watcher (launchd, every 30 minutes).

Usage: watcher.py | skip SKILL | skip-today SKILL | clear SKILL

Tick: ask regression_queue.py which suites are due; drop skills the user skipped; when the gate
passes (gate.py) move each remaining due skill to the "prompt" state in state.json. The watcher
never starts a model itself: run_command() is the command for a run the user accepts, wrapped in
`caffeinate -i` so the machine stays awake for it.

State (state.json in this watcher's state folder only):
  {"prompt": {skill: epoch}, "skip": [skill], "skip_today": {skill: "YYYY-MM-DD"}}
skip-today suppresses the prompt until the next local day; skip suppresses it until cleared.
Tests: scripts/tests/test_skill_regression_watcher.py.
"""
import datetime
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config  # noqa: E402
import gate  # noqa: E402

# Shared atomic JSON writer from the pr-revise watcher (same layout, no copy).
sys.path.insert(1, os.path.normpath(os.path.join(HERE, "..", "pr-revise-watcher")))
from atomic_json import write_json  # noqa: E402


def load_state(path=None):
    path = path or config.STATE_PATH
    try:
        with open(path) as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        state = {}
    return {"prompt": state.get("prompt", {}), "skip": state.get("skip", []),
            "skip_today": state.get("skip_today", {})}


def save_state(state, path=None):
    path = path or config.STATE_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_json(path, state, sort_keys=True, trailing_newline=True)


def today(now):
    return datetime.date.fromtimestamp(now).isoformat()


def suppressed(state, skill, now):
    return skill in state["skip"] or state["skip_today"].get(skill) == today(now)


def run_command(skill):
    """Command for one accepted run, wrapped in caffeinate -i. run_suite.py is the suite entry point."""
    return ["caffeinate", "-i", sys.executable, os.path.join(HERE, "run_suite.py"), skill]


def run_log_path(skill):
    """File an accepted run's stdout and stderr go to (in the watcher's state folder)."""
    return os.path.join(config.STATE_DIR, "runs", f"{skill}.log")


def due_skills(repo, now):
    out = subprocess.run([sys.executable, config.QUEUE_SCRIPT, "due", "--repo", repo, "--now", str(now)],
                         capture_output=True, text=True, check=True).stdout
    return [s for s in out.split() if s]


def tick(now, due, inputs, state_path=None):
    """Update state and return the skills now at the prompt. due and inputs are injectable."""
    state = load_state(state_path)
    # skip-today entries from earlier days are spent.
    state["skip_today"] = {s: d for s, d in state["skip_today"].items() if d >= today(now)}
    candidates = [s for s in due if not suppressed(state, s, now)]
    ok, _ = gate.check(inputs)
    if ok:
        for s in candidates:
            state["prompt"].setdefault(s, now)
    state["prompt"] = {s: t for s, t in state["prompt"].items() if s in due and not suppressed(state, s, now)}
    save_state(state, state_path)
    return sorted(state["prompt"])


def set_skip(skill, kind, now, state_path=None):
    state = load_state(state_path)
    if kind == "skip":
        if skill not in state["skip"]:
            state["skip"].append(skill)
    elif kind == "skip-today":
        state["skip_today"][skill] = today(now)
    else:
        state["skip"] = [s for s in state["skip"] if s != skill]
        state["skip_today"].pop(skill, None)
    state["prompt"].pop(skill, None)
    save_state(state, state_path)


def main(argv):
    now = int(time.time())
    if argv and argv[0] in ("skip", "skip-today", "clear"):
        if len(argv) != 2:
            print("usage: watcher.py skip|skip-today|clear SKILL", file=sys.stderr)
            return 2
        set_skip(argv[1], argv[0], now)
        return 0
    prompted = tick(now, due_skills(config.REPO, now), gate.read_inputs())
    for s in prompted:
        print(f"prompt: {s} regression suite due")
    import regression_alerts
    regression_alerts.announce(prompted)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
