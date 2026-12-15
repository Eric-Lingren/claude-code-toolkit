#!/usr/bin/env python3
"""Decision log for the pr-revise watcher.

What: one jsonl row per comment per run (Claude's pile, the user's decision, whether it was an
  override, rule id and rules version), plus dropped_but_needed rows. Each row is appended and
  fsynced at once, so a closed session resumes by reading rows back by PR and round.
  An override row also becomes one learning, written only by the existing single writer
  (scripts/learning/log-learning.py, run as a subprocess). Contract and the override mapping:
  contracts/pr-revise-decision-log-contract.md.
When: the pr-revise pipeline calls append() after each user decision, and
  mark_dropped_but_needed() on each new comment that arrives in a thread.

Env hooks: PR_REVISE_WATCHER_HOME relocates the log; PR_REVISE_LOG_LEARNING replaces the path of
  the learning writer script (tests point it at a stub).

CLI:
  decision_log.py [--log FILE] [--learning-script PATH] append --row JSON   (or JSON on stdin)
  decision_log.py [--log FILE] read --pr owner/repo#n --round N
  decision_log.py [--log FILE] mark-dbn --repo owner/repo --pr N --comment JSON --history JSON
"""
import argparse
import fcntl
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402

LEARNING_WRITER = os.path.join(HERE, "..", "learning", "log-learning.py")
DROPPED = ("drop", "decline")


class DecisionLogError(Exception):
    pass


class LearningWriteError(Exception):
    pass


def is_override(pile, decision):
    """Claude fix + user drop/decline; Claude ignore + user fix/keep. Ask is never an override."""
    if pile == "fix":
        return decision in DROPPED
    if pile == "ignore":
        return decision in ("fix", "keep")
    return False


def _log_path(log_path):
    return log_path or config.DECISION_LOG


def _schema():
    with open(config.DECISION_LOG_SCHEMA) as fh:
        return json.load(fh)


def validate(row):
    """List of error strings; empty when the row is valid."""
    import jsonschema
    errs = [f"{'/'.join(map(str, e.absolute_path)) or '<row>'}: {e.message}"
            for e in jsonschema.Draft7Validator(_schema()).iter_errors(row)]
    if not errs and row.get("kind") == "decision":
        if row["override"] != is_override(row["pile"], row["decision"]):
            errs.append("override: does not match the pile/decision mapping")
    return errs


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _all(log_path):
    rows = []
    try:
        with open(log_path) as fh:
            for line in fh:
                if line.strip():
                    try:
                        rows.append(json.loads(line))
                    except ValueError:
                        continue
    except FileNotFoundError:
        pass
    return rows


def all_rows(log_path=None):
    """Every row (decision and dropped_but_needed) in append order."""
    return _all(_log_path(log_path))


def read(log_path, pr, round_):
    """Decision rows for one PR and round (resume)."""
    return [r for r in _all(_log_path(log_path))
            if r.get("kind") == "decision" and r["pr"] == pr and r["round"] == round_]


def decided_ids(log_path, pr, round_):
    return {r["comment_id"] for r in read(log_path, pr, round_)}


def dropped_but_needed(log_path=None):
    return [r for r in _all(_log_path(log_path)) if r.get("kind") == "dropped_but_needed"]


def _write(log_path, row):
    """Append one row under an exclusive lock and fsync it. Returns False if a duplicate."""
    os.makedirs(os.path.dirname(log_path) or ".", exist_ok=True)
    with open(log_path, "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        for line in fh:
            try:
                old = json.loads(line)
            except ValueError:
                continue
            if row["kind"] == "decision" and old.get("kind") == "decision" and \
                    (old["pr"], old["round"], old["comment_id"]) == \
                    (row["pr"], row["round"], row["comment_id"]):
                return False
            if row["kind"] == "dropped_but_needed" and old.get("kind") == row["kind"] and \
                    (old["pr"], old["comment_id"], old["of_comment_id"]) == \
                    (row["pr"], row["comment_id"], row["of_comment_id"]):
                return False
        fh.seek(0, os.SEEK_END)
        fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return True


def _rollback(log_path, row):
    """Remove the one line matching row (exact serialization), so a failed learning can retry."""
    line = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
    with open(log_path, "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.seek(0)
        lines = fh.readlines()
        for i in range(len(lines) - 1, -1, -1):
            if lines[i] == line:
                del lines[i]
                break
        else:
            return
        fh.seek(0)
        fh.truncate()
        fh.writelines(lines)
        fh.flush()
        os.fsync(fh.fileno())


QUOTE_MAX = 80


def _learning_entry(row):
    # Employer-repo comment text must not be committed wholesale: keep the id plus a short
    # leading excerpt (still a verbatim substring of the comment).
    comment = " ".join((row.get("comment") or "").split())
    quote = f"comment {row['comment_id']}: {comment[:QUOTE_MAX]}" if comment else row["comment_id"]
    verb = ("Claude put a Fix comment in the fix pile and the user rejected it"
            if row["pile"] == "fix" else
            "Claude put a comment in the ignore pile and the user kept it as real work")
    return {
        "type": "self",
        "reported_by": "pr-revise",
        "improves_type": "process",
        "improves": "pr-revise",
        "cause": "other",
        "cause_label": "triage_override",
        "problem": f"{verb} ({row['pr']}, comment {row['comment_id']}, rule {row['rule_id']}).",
        "why_missed": f"Rule {row['rule_id']} v{row['rules_version']} assigned the {row['pile']} pile; "
                      f"the user decided {row['decision']}.",
        "lesson": f"Rule {row['rule_id']} v{row['rules_version']} sorted a comment into "
                  f"{row['pile']} and the user chose {row['decision']}. Revisit the rule.",
        "fix": None,
        "evidence": [{"source": "artifact", "ref": config.DECISION_LOG, "quote": quote}],
        "confidence": "confirmed",
        # No model picks a kind here; the sorting pass assigns one later.
        "correction_kind": "unsorted",
    }


def _write_learning(row, script):
    script = script or os.environ.get("PR_REVISE_LOG_LEARNING") or LEARNING_WRITER
    p = subprocess.run([sys.executable, script], input=json.dumps(_learning_entry(row)),
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise LearningWriteError(f"log-learning.py failed: {p.stderr.strip()}")


def append(row, log_path=None, learning_script=None):
    """Validate and persist one decision row; an override also becomes one learning.

    override is filled in from the mapping when absent. The row is on disk before the learning
    call; if the learning write fails the row is rolled back so a retry can write both. A duplicate (same pr, round, comment) is a no-op: no row, no second learning.
    """
    row = dict(row)
    row.setdefault("kind", "decision")
    row.setdefault("timestamp", _now())
    if row.get("kind") == "decision" and "override" not in row:
        row["override"] = is_override(row.get("pile"), row.get("decision"))
    errs = validate(row)
    if errs:
        raise DecisionLogError("; ".join(errs))
    path = _log_path(log_path)
    if not _write(path, row):
        return row
    if row["kind"] == "decision" and row["override"]:
        try:
            _write_learning(row, learning_script)
        except BaseException:
            _rollback(path, row)
            raise
    return row


def mark_dropped_but_needed(repo, pr, comment, thread_history, log_path=None):
    """Detect a reviewer re-raising a rejected fix, and record it.

    A new comment whose thread has an earlier comment with a decision row of pile fix and
    decision drop/decline is dropped-but-needed. Returns the recorded row, or None.
    """
    pr_key = f"{repo}#{pr}"
    path = _log_path(log_path)
    prior = {h.get("id") for h in thread_history or [] if h.get("id") != comment.get("id")}
    for r in _all(path):
        if (r.get("kind") == "decision" and r["pr"] == pr_key and r["pile"] == "fix"
                and r["decision"] in DROPPED and r["comment_id"] in prior):
            row = {"kind": "dropped_but_needed", "pr": pr_key, "comment_id": comment["id"],
                   "of_comment_id": r["comment_id"], "timestamp": _now()}
            errs = validate(row)
            if errs:
                raise DecisionLogError("; ".join(errs))
            _write(path, row)
            return row
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--log", default=None)
    ap.add_argument("--learning-script", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    append_parser = sub.add_parser("append")
    append_parser.add_argument("--row", default=None)
    read_parser = sub.add_parser("read")
    read_parser.add_argument("--pr", required=True)
    read_parser.add_argument("--round", type=int, required=True)
    mark_parser = sub.add_parser("mark-dbn")
    mark_parser.add_argument("--repo", required=True)
    mark_parser.add_argument("--pr", required=True)
    mark_parser.add_argument("--comment", required=True)
    mark_parser.add_argument("--history", default="[]")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "append":
            row = json.loads(args.row if args.row else sys.stdin.read())
            print(json.dumps(append(row, args.log, args.learning_script)))
        elif args.cmd == "read":
            print(json.dumps(read(args.log, args.pr, args.round)))
        else:
            print(json.dumps(mark_dropped_but_needed(
                args.repo, args.pr, json.loads(args.comment), json.loads(args.history), args.log)))
    except (DecisionLogError, LearningWriteError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
