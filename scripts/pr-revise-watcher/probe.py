#!/usr/bin/env python3
"""Probe record for the headless hook-fire launch blocker.

hook-probe.sh runs a headless `claude -p` under the cco profile and, if the worker guard
hook fired, writes <state_dir>/hook-probe.json via `probe.py record`. The watcher
entrypoint calls probe_passed(state_dir) and refuses to start without a passing record.

A record is only valid for the hook files it was taken against: editing the hook or the
guard invalidates it, so the probe must be re-run.

CLI:  probe.py record <state_dir>   write a passing record
      probe.py clear <state_dir>    remove any record (a failed probe leaves none)
      probe.py check <state_dir>    exit 0 if probe_passed, else 1 with the reason
"""
import hashlib
import json
import os
import sys
import time

HOOK_PATH = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "hooks", "pr-revise-worker-guard.sh"))
GUARD_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker_guard.py")


def record_path(state_dir):
    return os.path.join(state_dir, "hook-probe.json")


def guard_digest(hook_path=HOOK_PATH, guard_path=GUARD_PATH):
    h = hashlib.sha256()
    for p in (hook_path, guard_path):
        with open(p, "rb") as f:
            h.update(f.read())
    return h.hexdigest()


def write_record(state_dir, hook_path=HOOK_PATH, guard_path=GUARD_PATH):
    os.makedirs(state_dir, exist_ok=True)
    rec = {"passed": True, "ts": time.time(), "guard_sha256": guard_digest(hook_path, guard_path)}
    with open(record_path(state_dir), "w") as f:
        json.dump(rec, f)
    return rec


def clear_record(state_dir):
    try:
        os.remove(record_path(state_dir))
    except FileNotFoundError:
        pass


def probe_failure(state_dir, hook_path=HOOK_PATH, guard_path=GUARD_PATH):
    """None when a valid passing record exists, else the reason it does not."""
    try:
        with open(record_path(state_dir)) as f:
            rec = json.load(f)
    except (OSError, ValueError):
        return f"no readable probe record at {record_path(state_dir)}; run hook-probe.sh"
    if not isinstance(rec, dict) or rec.get("passed") is not True:
        return "probe record is not a pass; run hook-probe.sh"
    try:
        current = guard_digest(hook_path, guard_path)
    except OSError as e:
        return f"cannot read hook files: {e}"
    if rec.get("guard_sha256") != current:
        return "hook changed since the probe passed; re-run hook-probe.sh"
    return None


def probe_passed(state_dir, hook_path=HOOK_PATH, guard_path=GUARD_PATH):
    return probe_failure(state_dir, hook_path, guard_path) is None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or argv[0] not in ("record", "clear", "check"):
        print(__doc__, file=sys.stderr)
        return 2
    if argv[0] == "record":
        write_record(argv[1])
        return 0
    if argv[0] == "clear":
        clear_record(argv[1])
        return 0
    reason = probe_failure(argv[1])
    if reason:
        print(f"probe not passed: {reason}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
