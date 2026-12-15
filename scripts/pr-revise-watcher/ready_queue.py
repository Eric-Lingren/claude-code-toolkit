#!/usr/bin/env python3
"""Ready-to-merge queue for the pr-revise watcher, plus the run/notify-only eligibility rule.

A row is {key, repo, number, url, mode, added_at}; mode is "run" or "notify-only" (repo has
no repo-policy entry or its local checkout is missing). Rows live in
<STATE_DIR>/ready-queue.json and stay until the PR merges or closes (prune_to_open).

Named ready_queue, not queue: this directory is put first on sys.path, and a module called
queue would shadow the standard library's.

Usage: ready_queue.py   prints the rows as JSON.
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ledger  # noqa: E402

POLICY_PATH = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "resources", "repo-policy.json"))


def eligible(repo, policy_path=None, exists=os.path.isdir):
    """"run" when repo has a policy entry whose local_path exists, else "notify-only"."""
    try:
        with open(policy_path or POLICY_PATH) as fh:
            entry = json.load(fh).get(repo)
    except (OSError, ValueError):
        return "notify-only"
    if not isinstance(entry, dict) or not entry.get("local_path"):
        return "notify-only"
    return "run" if exists(os.path.expanduser(entry["local_path"])) else "notify-only"


def _path():
    return os.path.join(ledger.state_dir(), "ready-queue.json")


def _load():
    try:
        with open(_path()) as fh:
            return json.load(fh)
    except (FileNotFoundError, ValueError):
        return {}


def _save(rows):
    d = ledger.state_dir()
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".ready-")
    with os.fdopen(fd, "w") as fh:
        json.dump(rows, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, _path())


def add(repo, number, url, mode, now):
    """Add a row. Returns True when new, False when it was already queued."""
    rows = _load()
    key = "%s#%s" % (repo, number)
    if key in rows:
        return False
    rows[key] = {"key": key, "repo": repo, "number": number, "url": url, "mode": mode,
                 "added_at": now}
    _save(rows)
    return True


def remove(repo, number):
    rows = _load()
    if rows.pop("%s#%s" % (repo, number), None) is None:
        return False
    _save(rows)
    return True


def list_rows():
    return sorted(_load().values(), key=lambda r: (r["added_at"], r["key"]))


def prune_to_open(open_keys):
    """Drop rows whose PR is no longer open (merged or closed). Returns removed keys."""
    rows = _load()
    keep = set(open_keys)
    gone = [k for k in rows if k not in keep]
    for k in gone:
        del rows[k]
    if gone:
        _save(rows)
    return gone


if __name__ == "__main__":
    json.dump(list_rows(), sys.stdout, indent=2)
    sys.stdout.write("\n")
