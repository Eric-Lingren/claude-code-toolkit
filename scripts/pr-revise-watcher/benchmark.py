#!/usr/bin/env python3
"""Minimal benchmark case store for the pr-revise watcher.

What: one jsonl file (config.BENCHMARK_FILE) of benchmark cases. A case holds the stored facts of
  one comment, Claude's pile, rule_id, rules_version and the user's decision. Pinned cases stay
  permanently: nothing in this module removes or rewrites a case. A case is unique by
  (repo, pr, comment_id); adding it again is a no-op.
When: the safety monitor calls add_case() when it pauses a piece, so the offending comment is
  benchmarked automatically. Keep the store small.

Case fields: repo, pr ("Org/Repo#N"), comment_id, comment, facts, evidence, claude_pile, rule_id,
  rules_version, user_decision, reason (why it was added), pinned (bool), added (timestamp).
  Every reviewed decision adds a non-pinned case (record_reviewed, called by review_session). A
  pause-causing comment is pinned; if it was already stored unpinned the flag is raised in place
  (pinned only ever goes False -> True; nothing else in a case is rewritten).
  facts/evidence/comment come from the packet record of that comment, found by scanning the run
  dirs under config.RUNS_DIR (run.json -> packet_path, read from config.pipeline_dir: <run dir>/out for watcher runs),
  newest run first.

Replay snapshot (committed, facts only): `export-replay` writes contracts/pr-revise-replay-cases.json
  from the local store with an opaque case id (hash) and no comment text, paths, URLs, repo names or
  logins. replay.py replays it through the current rules with no model calls.
Ask rate: `stats` reports it; it is never a gate.

CLI:  benchmark.py list | stats | export-replay [--out FILE]
"""
import argparse
import fcntl
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402


def _key(case):
    return (case.get("repo"), case.get("pr"), case.get("comment_id"))


def cases(path=None):
    """All stored cases, oldest first."""
    out = []
    try:
        with open(path or config.BENCHMARK_FILE) as fh:
            for line in fh:
                if line.strip():
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
    except FileNotFoundError:
        pass
    return out


def add_case(case, pinned=True, path=None):
    """Append a case unless (repo, pr, comment_id) is already stored. Returns True if added."""
    path = path or config.BENCHMARK_FILE
    row = dict(case, pinned=bool(pinned))
    row.setdefault("added", datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    # Lock a sidecar file: replacing the store changes its inode, which would strand a lock held on it.
    with open(path + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(path) as fh:
                lines = fh.read().splitlines()
        except FileNotFoundError:
            lines = []
        for line_no, line in enumerate(lines):
            try:
                old = json.loads(line)
            except ValueError:
                continue
            if _key(old) == _key(row):
                if row["pinned"] and not old.get("pinned"):
                    lines[line_no] =json.dumps(dict(old, pinned=True), ensure_ascii=False, separators=(",", ":"))
                    _write_atomic(path, "\n".join(lines) + "\n")
                return False
        with open(path, "a") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
    return True


def _write_atomic(path, text):
    """Replace the store through a temp file in the same directory; a crash leaves the old file intact."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=".benchmark.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def packet_record(repo, pr_number, comment_id):
    """The packet record of one comment, or None. Scans run dirs, newest run last in name order."""
    try:
        names = sorted(os.listdir(config.RUNS_DIR), reverse=True)
    except OSError:
        return None
    for n in names:
        try:
            with open(os.path.join(config.pipeline_dir(os.path.join(config.RUNS_DIR, n)), "run.json"),
                      encoding="utf-8") as fh:
                run = json.load(fh)
            if run.get("repo") != repo or str(run.get("pr")) != str(pr_number) or not run.get("packet_path"):
                continue
            with open(run["packet_path"], encoding="utf-8") as fh:
                packet = json.load(fh)
        except (OSError, ValueError):
            continue
        for rec in packet.get("records") or []:
            if rec.get("comment_id") == comment_id:
                return rec
    return None


def case_from_decision(row, reason):
    """Build a case from a decision-log row (pile, decision, rule) plus its packet record."""
    pr_key = row["pr"]
    repo, _, number = pr_key.partition("#")
    rec = packet_record(repo, number, row["comment_id"]) or {}
    return {
        "repo": repo, "pr": pr_key, "comment_id": row["comment_id"],
        "comment": rec.get("comment") or row.get("comment") or "",
        "facts": rec.get("facts") or {}, "evidence": rec.get("evidence") or [],
        "claude_pile": row["pile"], "rule_id": row["rule_id"], "rules_version": row["rules_version"],
        "user_decision": row["decision"], "reason": reason,
    }


def record_reviewed(row):
    """A reviewed decision adds one labeled, non-pinned case. Returns True if added."""
    return add_case(case_from_decision(row, "reviewed"), pinned=False)


def expected_pile(case):
    """The pile the user's decision says the comment belonged in (the label)."""
    decision, pile = case.get("user_decision"), case.get("claude_pile")
    if decision == "fix":
        return "fix"
    if decision in ("drop", "decline"):
        return "ignore"
    if decision == "keep":
        return "ask"
    return pile


def ask_rate(rows, key="claude_pile"):
    """Share of rows whose pile is ask, or None when there are none. Reported only, never a gate."""
    rows = list(rows)
    return round(sum(1 for r in rows if r.get(key) == "ask") / len(rows), 4) if rows else None


def stats(path=None):
    cs = cases(path)
    by = {}
    for c in cs:
        by[c.get("claude_pile")] = by.get(c.get("claude_pile"), 0) + 1
    return {"total": len(cs), "pinned": sum(1 for c in cs if c.get("pinned")), "by_pile": by,
            "ask_rate": ask_rate(cs), "gate": None}


def case_id(case):
    """Opaque stable id: a hash of (repo, pr, comment_id); reveals none of them."""
    raw = "\x1f".join(str(x) for x in _key(case))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def replay_case(case):
    """Facts-only replay row for one stored case (no comment text, paths, URLs, repos, logins)."""
    import rules
    facts = rules.normalize_facts(case.get("facts") or {})
    return {"case_id": case_id(case), "facts": facts, "expected_pile": case.get("claude_pile"),
            "rule_id": case.get("rule_id"), "rules_version": case.get("rules_version"),
            "user_decision": case.get("user_decision"), "pinned": bool(case.get("pinned"))}


DEFAULT_REPLAY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "contracts",
                              "pr-revise-replay-cases.json")


def export_replay(out=None, path=None):
    """Write the redacted replay snapshot from the local store. Returns the case count."""
    rows = sorted((replay_case(c) for c in cases(path)), key=lambda r: r["case_id"])
    out = out or DEFAULT_REPLAY
    with open(out, "w", encoding="utf-8") as fh:
        json.dump({"cases": rows}, fh, indent=2)
        fh.write("\n")
    return len(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["list", "stats", "export-replay"])
    ap.add_argument("--out", help="export-replay target (default: the committed snapshot)")
    args = ap.parse_args(argv)
    if args.cmd == "stats":
        print(json.dumps(stats()))
    elif args.cmd == "export-replay":
        print(json.dumps({"exported": export_replay(args.out)}))
    else:
        for c in cases():
            print(json.dumps(c))
    return 0


if __name__ == "__main__":
    sys.exit(main())
