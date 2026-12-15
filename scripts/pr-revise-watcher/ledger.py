#!/usr/bin/env python3
"""Permanent comment ledger for the pr-revise watcher.

What: remembers every PR comment the watcher has seen (by GraphQL node ID), a fingerprint of
its text, and whether it has been processed. Gives collect.py three answers per comment:
new (never processed), edited (processed, but the text changed since), or known (skip).
Also tracks rounds per PR: round N+1 starts once round N has comments marked processed.
When: collect.py calls observe() on each harvest; the packet slice calls mark_processed(ids)
only after a packet validates. Harvest alone never marks anything processed.

State: <PR_REVISE_WATCHER_HOME or ~/.local/state/pr-revise-watcher>/ledger.json. Shape:
  {"version": 1, "comments": {"<id>": {"pr": "owner/repo#n", "fingerprint": "<sha256>",
     "processed_fingerprint": "<sha256>" | null, "round": n, "processed_round": n | null,
     "processed_at": "<iso>" | null}}}
fingerprint is the latest text seen; processed_fingerprint is the text that was processed.
A comment is pending while they differ (or processed_fingerprint is null).

CLI: ledger.py mark-processed <id> [<id> ...]
"""
import contextlib
import fcntl
import hashlib
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import atomic_json  # noqa: E402
import config  # noqa: E402

VERSION = 1


def state_dir():
    # Read per call (not config.STATE_DIR) so tests that set the env var after import still isolate.
    return config.IDENTITY.state_dir()


def ledger_path():
    return os.path.join(state_dir(), "ledger.json")


def fingerprint(body):
    return hashlib.sha256((body or "").encode("utf-8")).hexdigest()


def _load():
    try:
        with open(ledger_path()) as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {"version": VERSION, "comments": {}}
    data.setdefault("comments", {})
    return data


def _save(data):
    os.makedirs(state_dir(), exist_ok=True)
    atomic_json.write_json(ledger_path(), data, prefix=".ledger-", sort_keys=True, trailing_newline=True)


@contextlib.contextmanager
def _locked():
    os.makedirs(state_dir(), exist_ok=True)
    with open(os.path.join(state_dir(), "ledger.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _processed_round(entry):
    return entry.get("processed_round") or 0


def observe(pr_key, comments):
    """Record that these comments were harvested for pr_key. Never marks any processed.

    comments: iterable of dicts with `id` and `body`.
    Returns {"round", "stacks_on_round", "prior_round_ids", "statuses"} where statuses maps
    each comment id to "new", "edited" or "known" ("known" = processed, text unchanged).
    """
    with _locked():
        data = _load()
        entries = data["comments"]
        done = max([_processed_round(e) for e in entries.values() if e.get("pr") == pr_key] or [0])
        current = done + 1
        statuses = {}
        dirty = False
        for c in comments:
            fp = fingerprint(c.get("body"))
            entry = entries.get(c["id"])
            if entry is None:
                entry = entries[c["id"]] = {"pr": pr_key, "fingerprint": fp,
                                            "processed_fingerprint": None, "round": current,
                                            "processed_round": None, "processed_at": None}
                statuses[c["id"]] = "new"
                dirty = True
                continue
            if entry.get("fingerprint") != fp:
                entry["fingerprint"] = fp
                dirty = True
            if entry.get("processed_fingerprint") is None:
                statuses[c["id"]] = "new"
            elif entry["processed_fingerprint"] != fp:
                statuses[c["id"]] = "edited"
            else:
                statuses[c["id"]] = "known"
                continue
            if entry.get("round") != current:
                entry["round"] = current
                dirty = True
        # Steady-state harvest (everything known, nothing edited) changes nothing: skip the rewrite.
        if dirty or not os.path.exists(ledger_path()):
            _save(data)
        pending = {i for i, s in statuses.items() if s != "known"}
        prior = sorted(i for i, e in entries.items()
                       if e.get("pr") == pr_key and e.get("processed_fingerprint") is not None
                       and i not in pending)
        return {"round": current, "stacks_on_round": done or None,
                "prior_round_ids": prior, "statuses": statuses}


def mark_processed(ids):
    """Mark comments processed at the text last observed. Call only after the packet validates.

    Raises KeyError (and changes nothing) if any id was never observed by a harvest.
    """
    ids = list(ids)
    with _locked():
        data = _load()
        entries = data["comments"]
        unknown = [comment_id for comment_id in ids if comment_id not in entries]
        if unknown:
            raise KeyError("never observed by a harvest: " + ", ".join(unknown))
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for comment_id in ids:
            entry = entries[comment_id]
            entry["processed_fingerprint"] = entry["fingerprint"]
            entry["processed_round"] = entry["round"]
            entry["processed_at"] = now
        _save(data)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) < 2 or argv[0] != "mark-processed":
        sys.stderr.write("usage: ledger.py mark-processed <comment-id> [<comment-id> ...]\n")
        return 2
    try:
        mark_processed(argv[1:])
    except KeyError as exc:
        sys.stderr.write("error: %s\n" % exc.args[0])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
