#!/usr/bin/env python3
"""eval_score.py: scripted score and judge vote counting for a skill benchmark. No model does arithmetic.

Usage: eval_score.py RESULTS.json --applicable KIND,KIND,... [--against OTHER.json]

What: a pure function over a results file. Score = estimated pass rate of "user accepts with zero corrections".
  Results file: {"cases": [{"id", "retired"?: bool, "assertions": [{"correction_kind", "result"?: bool, "votes"?: [bool|"pass"|"fail", x3]}]}],
                 "total_cases"?: int}
  Assertion: a scripted `result` (a regex or schema check) decides alone; otherwise 3 judge votes, 2 of 3 decides (a 1-2 split fails).
    An assertion with neither a result nor 3 votes is unfinished.
  Weight: within a case, each applicable correction kind present carries an equal share; the assertions of a kind split that
    share equally. A kind not in `applicable` drops out (no assertions counted, no free points). A case with no applicable
    kind is skipped. Retired cases are skipped. Run score = mean of the case scores.
  Incomplete: any unfinished assertion, or fewer finished cases than total_cases, gives
    "incomplete, N of M test cases" and no score. N = finished non-retired cases, M = non-retired total (or total_cases).
  Compare: only cases present and non-retired in both runs count; both scored on that same set.
Who: the learnings lane benchmark path (benchmark runner).
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import HELD_OUT_GAP  # noqa: E402

PASS_WORDS = {"pass", "passed", "true", "yes"}


def _vote(v):
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in PASS_WORDS


class UntrustedJudgeError(RuntimeError):
    """Scoring was asked to use a judge setup that failed calibration (see judge_calibration.py)."""


def require_trusted(trust):
    """Raise UntrustedJudgeError when the trust record says the setup is untrusted. None (no record) passes."""
    if trust is not None and not trust.get("trusted"):
        raise UntrustedJudgeError(
            f"judge setup {trust.get('setup')!r} is untrusted ({len(trust.get('failures') or [])} calibration failures); fix it before scoring")


def assertion_outcome(assertion):
    """True/False for a finished assertion; None when unfinished. Scripted result wins; else 2 of 3 votes decide."""
    if isinstance(assertion.get("result"), bool):
        return assertion["result"]
    votes = assertion.get("votes")
    if not isinstance(votes, list) or len(votes) != 3:
        return None
    if any(v is None for v in votes):
        return None  # an unparsable judge reply is an unfinished vote, not a failing one
    return sum(1 for v in votes if _vote(v)) >= 2


def case_score(case, applicable):
    """(status, score). status: "scored", "skipped" (no applicable kind) or "unfinished". score None unless scored."""
    by_kind = {}
    for a in case.get("assertions") or []:
        out = assertion_outcome(a)
        if out is None:
            return "unfinished", None
        by_kind.setdefault(a.get("correction_kind"), []).append(out)
    kinds = [k for k in by_kind if k in applicable]
    if not kinds:
        return "skipped", None
    share = 1.0 / len(kinds)
    return "scored", sum(share * sum(by_kind[k]) / len(by_kind[k]) for k in kinds)


def _live(results, ids=None):
    cases = [c for c in results.get("cases") or [] if not c.get("retired")]
    return [c for c in cases if ids is None or c.get("id") in ids]


def score(results, applicable, ids=None, judge_trust=None):
    """Refuses (UntrustedJudgeError) when judge_trust marks the judge setup untrusted.
    {"complete": True, "score": float|None, "cases": {id: score}} or {"complete": False, "message": "incomplete, N of M test cases"}."""
    require_trusted(judge_trust)
    applicable = set(applicable)
    live = _live(results, ids)
    total = len(live) if ids is not None else max(len(live), int(results.get("total_cases") or 0))
    scores, finished = {}, 0
    for c in live:
        status, s = case_score(c, applicable)
        if status == "unfinished":
            continue
        finished += 1
        if status == "scored":
            scores[c.get("id")] = s
    if finished < total:
        return {"complete": False, "message": f"incomplete, {finished} of {total} test cases"}
    mean = sum(scores.values()) / len(scores) if scores else None
    return {"complete": True, "score": mean, "cases": scores}


def split_report(results, applicable, gap=None):
    """Tuning and held-out scores side by side. Cases with held_out true are held out, the rest tuning.
    {"complete": True, "tuning", "held_out", "gap" (tuning - held_out, None if either side has no score), "overfit": bool}
    overfit is True when held_out is below tuning by more than gap (default config.HELD_OUT_GAP): the improve loop is
    likely tuning to the test. Incomplete runs give the incomplete message and no scores."""
    gap = HELD_OUT_GAP if gap is None else gap
    ids = {True: set(), False: set()}
    for c in _live(results):
        ids[c.get("held_out") is True].add(c.get("id"))
    sides = {}
    for name, flag in (("tuning", False), ("held_out", True)):
        r = score(results, applicable, ids[flag])
        if not r["complete"]:
            return {"complete": False, "message": r["message"]}
        sides[name] = r["score"]
    t, h = sides["tuning"], sides["held_out"]
    diff = None if t is None or h is None else t - h
    return {"complete": True, "tuning": t, "held_out": h, "gap": diff, "overfit": diff is not None and diff > gap}


def compare(a, b, applicable):
    """Both runs scored on the cases present and non-retired in both."""
    shared = {c.get("id") for c in _live(a)} & {c.get("id") for c in _live(b)}
    ra, rb = score(a, applicable, shared), score(b, applicable, shared)
    if not ra["complete"] or not rb["complete"]:
        return {"complete": False, "message": (ra if not ra["complete"] else rb)["message"]}
    delta = None if ra["score"] is None or rb["score"] is None else rb["score"] - ra["score"]
    return {"complete": True, "shared_cases": sorted(shared), "a": ra["score"], "b": rb["score"], "delta": delta}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Score a results file.")
    ap.add_argument("results")
    ap.add_argument("--applicable", required=True, help="comma-separated applicable correction kinds")
    ap.add_argument("--split", action="store_true", help="report tuning and held-out scores and the overfit flag")
    ap.add_argument("--trust", help="judge_trust.json; scoring refuses when the setup is untrusted")
    ap.add_argument("--against", help="second results file; compare on shared cases")
    args = ap.parse_args(argv)
    applicable = [k for k in args.applicable.split(",") if k]
    first = json.loads(Path(args.results).read_text())
    trust = json.loads(Path(args.trust).read_text()) if args.trust else None
    try:
        require_trusted(trust)
    except UntrustedJudgeError as e:
        print(json.dumps({"complete": False, "message": str(e)}, indent=2))
        return 2
    if args.split:
        out = split_report(first, applicable)
    elif args.against:
        out = compare(first, json.loads(Path(args.against).read_text()), applicable)
    else:
        out = score(first, applicable, judge_trust=trust)
    print(json.dumps(out, indent=2))
    return 0 if out["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
