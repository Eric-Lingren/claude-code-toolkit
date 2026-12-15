#!/usr/bin/env python3
"""eval_backfill.py: test cases for a skill that just crossed the eligibility line.

What: backfill(skill, rows, draft, runner, ...) builds one test case per usable correction of the skill, already-applied
  ones included (a correction is usable unless its status is "invalid"). Each drafted case goes through
  admission_gate.admit(case, row, runner): fail-before is checked against the commit before the row's fix
  (`<merged_sha>^`; a row with no fixing commit uses its dotfiles_sha, or its dotfiles_base_sha when that commit is
  gone from the repo, and HEAD after). Only admitted cases are returned.
  A skill below config.EVAL_ELIGIBLE_MIN_CORRECTIONS (and not recorded eligible in `prior`) gets nothing: {"eligible": False}.
  draft(row, doc) returns a case ({"scenario", "assertions"}) or None; runner(case, ref) is the gate's runner. Both injected.
  Returns {"eligible", "cases": [admitted cases], "results": [{id, verdict, reason}]}; admitted scenarios are added to doc
  as the loop goes so names stay unique. Nothing is written.
CLI: none.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

eval_eligibility = load_module("eval_eligibility", HERE / "eval_eligibility.py")
admission_gate = load_module("admission_gate", HERE / "admission_gate.py")


def backfill(skill, rows, draft, runner, doc=None, prior=()):
    if skill not in eval_eligibility.compute_eligible(rows, prior):
        return {"eligible": False, "cases": [], "results": []}
    doc = dict(doc or {})
    cases, results = [], []
    members = [r for r in rows if r.get("improves") == skill and eval_eligibility.is_skill_correction(r)
               and eval_eligibility.is_usable(r)]
    members.sort(key=lambda r: str(r.get("timestamp") or ""))
    for row in members:
        case = draft(row, doc)
        if case is None:
            results.append({"id": row.get("id"), "verdict": "undrafted", "reason": "no test case drafted"})
            continue
        verdict = admission_gate.admit(case, row, runner)
        results.append({"id": row.get("id"), "verdict": verdict["verdict"], "reason": verdict["reason"]})
        if verdict["admitted"]:
            cases.append(case)
            doc["scenarios"] = list(doc.get("scenarios") or []) + [case["scenario"]]
    return {"eligible": True, "cases": cases, "results": results}
