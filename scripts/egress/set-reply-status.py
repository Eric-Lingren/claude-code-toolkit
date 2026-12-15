#!/usr/bin/env python3
"""Write a relay outcome back onto a reply task in the task file.

  set-reply-status.py <task-file> <task-id> <outcome>

Outcome -> task status: posted, resolved, copy-only -> done; failed -> failed; skipped -> unchanged
(the reply stays not_started so a later relay run can pick it up). Only task_type "reply" tasks
are touched, and the file is rewritten atomically. Prints one JSON line {"task_id", "status"}.
Exit 0 ok, 1 unknown task / not a reply task / unreadable file, 2 bad arguments.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pr-revise-watcher"))
import config  # noqa: E402

STATUS = {"posted": "done", "resolved": "done", "copy-only": "done", "failed": "failed", "skipped": None}


def set_status(path, task_id, outcome):
    with open(path, encoding="utf-8") as fh:
        doc = json.load(fh)
    task = next((t for t in doc.get("tasks", []) if t.get("id") == task_id), None)
    if task is None:
        raise ValueError(f"no task {task_id} in {path}")
    if task.get("task_type") != "reply":
        raise ValueError(f"{task_id} is not a reply task")
    new = STATUS[outcome]
    if new is not None:
        task["status"] = new
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    return task["status"]


def main(argv=None):
    config.refuse_in_worker("set-reply-status")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("task_file")
    ap.add_argument("task_id")
    ap.add_argument("outcome", choices=sorted(STATUS))
    args = ap.parse_args(argv)
    try:
        status = set_status(args.task_file, args.task_id, args.outcome)
    except (OSError, ValueError) as e:
        print(f"set-reply-status: {e}", file=sys.stderr)
        return 1
    print(json.dumps({"task_id": args.task_id, "status": status}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
