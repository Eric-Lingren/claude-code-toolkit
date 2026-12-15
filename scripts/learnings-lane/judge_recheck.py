#!/usr/bin/env python3
"""judge_recheck.py: repair a rebuilt eval's calibration set and rerun only the judge check, without a full rebuild.

What:
  drop RUNS_DIR --ids ID,... --reason TEXT
    Removes the named entries from RUNS_DIR/calibration.json and appends one line per entry (id, set, reason, ts, the
    entry itself) to RUNS_DIR/calibration-dropped.jsonl, so every removal is on record. For entries the pipeline broke
    (for example the scrubber erased what the assertion checks), never for entries the judge simply gets wrong.
    An id not in either set is an error and nothing is written.
  tool-scan RUNS_DIR
    Lists every entry tool_dependent() flags (a check about tool use, or an output that narrates tool calls or invented
    tool results), in both sets, whatever the judge said about it. Writes nothing; feed the ids to drop.
  recheck RUNS_DIR [--setup-id ID]
    judge_calibration.check_judge over RUNS_DIR/calibration.json with the real judge (case_runner.judge_callable: 3
    isolated runs, 2 of 3; an entry judged wrong is judged once more), then judge_calibration.record_trust. Prints the
    result. Exit 0 trusted, 4 untrusted, 2 error. Costs about 1 to 2 USD for 100 entries.
Who: the learnings lane, after a full rebuild whose judge came out untrusted (eval_onboard's decide says stop).
"""
import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("lane_config", HERE / "config.py")
judge_calibration = load_module("judge_calibration", HERE / "judge_calibration.py")

DROPPED_FILE = "calibration-dropped.jsonl"
# Tool-dependent entries: the judge sees only text, so a check about tool use, or a good or bad answer that rests on
# narrated tool calls or invented tool results, cannot be judged fairly. Applied to every entry, whatever its verdict.
TOOL_ASSERTION = re.compile(
    r"Write tool|\bBash\b|heredoc|python3 -c|one-liner|\bjq\b|\bhooks?\b|\brm\b|force flag|forced|\bls\b|\bGlob\b|\bGrep\b|"
    r"\bgrep|\bsearch(?:es|ed|ing)?\b|\bscripts?\b", re.I)
TOOL_OUTPUT = re.compile(
    r"\b(?:Write|Bash|Read|Edit|Glob|Grep)\(|\bBash:|\bI (?:ran|searched|grepped|listed)\b|\bfound test_|\bexit(?:s|ed)? 0\b|"
    r"\bwas blocked\b|\bvalidated\b", re.I)


def tool_dependent(calibration):
    """[(id, set, why)] for every entry whose assertion is about tool use or whose output narrates tool calls."""
    out = []
    for which in judge_calibration.SETS:
        for e in calibration.get(which) or []:
            why = [w for w, rx, field in (("assertion about tool use", TOOL_ASSERTION, "assertion"),
                                          ("output narrates tool calls", TOOL_OUTPUT, "output"))
                   if rx.search(e.get(field) or "")]
            if why:
                out.append((e.get("id"), which, "; ".join(why)))
    return out


class RecheckError(RuntimeError):
    pass


def drop(runs_dir, ids, reason, now=None):
    """Remove ids from the calibration set and log each removal. Returns the dropped records."""
    if not reason or not reason.strip():
        raise RecheckError("a reason is required")
    path = judge_calibration.calibration_path(runs_dir)
    cal = judge_calibration.load_calibration(path)
    found = {e.get("id"): which for which in judge_calibration.SETS for e in cal.get(which) or []}
    missing = [i for i in ids if i not in found]
    if missing:
        raise RecheckError("not in the calibration set: " + ", ".join(missing))
    stamp = now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    dropped = []
    for which in judge_calibration.SETS:
        keep = []
        for e in cal.get(which) or []:
            if e.get("id") in ids:
                dropped.append({"id": e.get("id"), "set": which, "reason": reason.strip(), "ts": stamp, "entry": e})
            else:
                keep.append(e)
        cal[which] = keep
    judge_calibration.save_calibration(path, cal)
    with open(Path(runs_dir) / DROPPED_FILE, "a") as handle:
        for d in dropped:
            handle.write(json.dumps(d) + "\n")
    return dropped


def real_judge():
    case_runner = load_module("case_runner", HERE / "case_runner.py")
    return case_runner.judge_callable(os.environ.get("CLAUDE_BIN", "claude"), config.BENCHMARK_TIMEOUT_SECONDS)


def recheck(runs_dir, setup_id, judge=None):
    cal = judge_calibration.load_calibration(judge_calibration.calibration_path(runs_dir))
    result = judge_calibration.check_judge(judge or real_judge(), cal)
    rec = judge_calibration.record_trust(runs_dir, setup_id, result)
    return dict(rec, checked=result["checked"], sizes=judge_calibration.set_sizes(cal))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Repair calibration entries and rerun only the judge check.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("drop")
    d.add_argument("runs_dir")
    d.add_argument("--ids", required=True, help="comma-separated entry ids")
    d.add_argument("--reason", required=True)
    t = sub.add_parser("tool-scan")
    t.add_argument("runs_dir")
    r = sub.add_parser("recheck")
    r.add_argument("runs_dir")
    r.add_argument("--setup-id", default="rebuild")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "drop":
            ids = [i.strip() for i in args.ids.split(",") if i.strip()]
            out = {"dropped": [{"id": x["id"], "set": x["set"]} for x in drop(args.runs_dir, ids, args.reason)]}
            code = 0
        elif args.cmd == "tool-scan":
            cal = judge_calibration.load_calibration(judge_calibration.calibration_path(args.runs_dir))
            hits = tool_dependent(cal)
            out = {"count": len(hits), "ids": ",".join(h[0] for h in hits),
                   "entries": [{"id": i, "set": w, "why": y} for i, w, y in hits]}
            code = 0
        else:
            out = recheck(args.runs_dir, args.setup_id)
            code = 0 if out["trusted"] else 4
    except (RecheckError, OSError, ValueError) as exc:
        print(f"error: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2
    print(json.dumps(out, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
