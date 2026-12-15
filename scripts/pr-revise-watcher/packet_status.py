#!/usr/bin/env python3
"""Look up the review state of a PR's packet.

CLI:  packet_status.py status --repo Org/Repo (--branch B | --pr N)
Prints unreviewed | reviewed | dead | none and exits 0. Non-zero only on a bad index.

Contract: reads config.PACKET_INDEX (<STATE_DIR>/packet-index.json):
  {"entries": [{"repo": "Org/Repo", "pr": 7, "branch": "feat/x", "round": 1,
                "review_state": "unreviewed|reviewed|dead"}]}
The entry with the highest round for the PR wins. A missing review_state means
unreviewed. No index file or no matching entry prints none.
"""
import argparse
import contextlib
import fcntl
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import atomic_json  # noqa: E402
import config  # noqa: E402

STATES = ("unreviewed", "reviewed", "dead")


@contextlib.contextmanager
def _locked(path):
    """Exclusive flock on a sidecar lock file so index read-modify-write cycles serialize."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _save(path, data):
    """Atomic write through a unique temp file in the same directory."""
    atomic_json.write_json(path, data, prefix=".packet-index.")


def lookup(repo, branch=None, pr=None, index_path=None):
    path = index_path or config.PACKET_INDEX
    if not os.path.exists(path):
        return "none"
    with open(path) as f:
        data = json.load(f)
    best = None
    for ent in data.get("entries", []):
        if ent.get("repo") != repo:
            continue
        if pr is not None and str(ent.get("pr")) != str(pr):
            continue
        if branch is not None and ent.get("branch") != branch:
            continue
        if best is None or ent.get("round", 0) >= best.get("round", 0):
            best = ent
    if best is None:
        return "none"
    state = best.get("review_state", "unreviewed")
    return state if state in STATES else "unreviewed"


def register(repo, pr, branch, round_, review_state="unreviewed", index_path=None, collect_sha256=None):
    """Add (or replace) the index entry for this PR round. New packets start unreviewed."""
    path = index_path or config.PACKET_INDEX
    with _locked(path):
        data = _load(path)
        entries = [e for e in data.get("entries", [])
                   if not (e.get("repo") == repo and str(e.get("pr")) == str(pr) and e.get("round") == round_)]
        entries.append({"repo": repo, "pr": pr, "branch": branch, "round": round_,
                        "review_state": review_state})
        if collect_sha256:
            entries[-1]["collect_sha256"] = collect_sha256
        data["entries"] = entries
        _save(path, data)


def _load(path):
    if not os.path.exists(path):
        return {"entries": []}
    with open(path) as f:
        return json.load(f)


def unreviewed(index_path=None):
    """Index entries still unreviewed (a missing review_state counts as unreviewed)."""
    data = _load(index_path or config.PACKET_INDEX)
    return [e for e in data.get("entries", []) if e.get("review_state", "unreviewed") == "unreviewed"]


def mark_dead(repo, pr, index_path=None):
    """Mark every unreviewed packet of this PR dead (its PR merged or closed before review).
    Reviewed packets keep their state. Returns the number of entries changed."""
    config.refuse_in_worker("packet_status.mark_dead")
    path = index_path or config.PACKET_INDEX
    with _locked(path):
        data = _load(path)
        changed = 0
        for e in data.get("entries", []):
            if (e.get("repo") == repo and str(e.get("pr")) == str(pr)
                    and e.get("review_state", "unreviewed") == "unreviewed"):
                e["review_state"] = "dead"
                changed += 1
        if changed:
            _save(path, data)
        return changed


def mark_reviewed(repo, pr, rounds=None, index_path=None):
    """Mark this PR's unreviewed packets reviewed (all of them, or only the listed rounds).
    The live review flow calls this at its single final confirmation, before gxpush runs.
    Dead and already-reviewed entries are left alone. Returns the number of entries changed."""
    config.refuse_in_worker("packet_status.mark_reviewed")
    path = index_path or config.PACKET_INDEX
    with _locked(path):
        data = _load(path)
        changed = 0
        for e in data.get("entries", []):
            if (e.get("repo") == repo and str(e.get("pr")) == str(pr)
                    and e.get("review_state", "unreviewed") == "unreviewed"
                    and (rounds is None or e.get("round") in rounds)):
                e["review_state"] = "reviewed"
                changed += 1
        if changed:
            _save(path, data)
        return changed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("status")
    st.add_argument("--repo", required=True)
    g = st.add_mutually_exclusive_group(required=True)
    g.add_argument("--branch")
    g.add_argument("--pr")
    args = ap.parse_args(argv)
    try:
        print(lookup(args.repo, args.branch, args.pr))
    except (OSError, ValueError, AttributeError) as e:
        print(f"packet_status: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
