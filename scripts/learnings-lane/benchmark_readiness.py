#!/usr/bin/env python3
"""benchmark_readiness.py: per-skill report of whether a skill's benchmark can be trusted for progress and regression claims.

Usage: benchmark_readiness.py LEARNINGS_FILE [--groups FILE] [--history FILE] [--shared-root DIR] [--json] [--out FILE]

What: for each skill that has an eval.json or 10 or more usable corrections (config.EVAL_ELIGIBLE_MIN_CORRECTIONS), prints:
  - rows by status (a row with no status field counts as "none")
  - applied rows with merged_sha, applied rows with applied_quote
  - groups that are verifiable (admission_gate.group_verifiable: any member has a fix commit or a recorded state whose commit
    is still in the repo: dotfiles_sha, else dotfiles_base_sha)
  - projected regression cases (verifiable group with a fix-commit member) and open cases (no member has a fix commit, one
    is an open candidate: status captured or stale with a recorded state)
  - calibration sources found: known-good = history records used downstream and not corrected; known-bad = history
    records corrected, plus usable correction rows that carry a trace
  - reachable flags: regression bar (REGRESSION_BAR, 10 projected regression cases) and calibration bars (CALIBRATION_BAR,
    5 known-bad and 5 known-good).
Groups: mistake groups come from a model, and this script makes no model call. Without --groups every usable correction
  is its own group, which is an upper bound on cases. --groups FILE is a JSON list (or {"groups": [...]}) of
  {"skill", "member_ids"}; use it for the real groups.
History: --history FILE is a JSON list of judge_calibration history records ({"skill"?, "corrected", "downstream_used"}).
Read-only: never writes the learnings file; the only file written is --out (the report).
Who: the learnings lane benchmark path; the number that says whether a benchmark's progress and regression claims hold.
"""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("lane_config", HERE / "config.py")
eval_eligibility = load_module("eval_eligibility", HERE / "eval_eligibility.py")
admission_gate = load_module("admission_gate", HERE / "admission_gate.py")

REGRESSION_BAR = 10
CALIBRATION_BAR = 5


def load_json_list(path, key=None):
    data = json.loads(Path(path).read_text())
    if isinstance(data, dict) and key:
        data = data.get(key) or []
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def skills_with_eval(shared_root=None):
    root = Path(shared_root) if shared_root else HERE.parent.parent
    runs = root.joinpath(*config.EVAL_RUNS_SUBPATH)
    if not runs.is_dir():
        return set()
    return {p.parent.name for p in runs.glob("*/eval.json")}


def skill_groups(skill, rows, groups):
    """List of member-row lists for the skill. Explicit groups when given, else one group per row."""
    if groups is None:
        return [[r] for r in rows]
    by_id = {r.get("id"): r for r in rows}
    out = []
    for g in groups:
        if g.get("skill") not in (None, skill):
            continue
        members = [by_id[i] for i in g.get("member_ids") or [] if i in by_id]
        if members:
            out.append(members)
    return out


def report_skill(skill, all_rows, groups=None, history=None):
    rows = [r for r in all_rows if r.get("improves") == skill and eval_eligibility.is_skill_correction(r)
            and eval_eligibility.is_usable(r)]
    status = {}
    for r in rows:
        key = r.get("status") or "none"
        status[key] = status.get(key, 0) + 1
    applied = [r for r in rows if r.get("status") == "applied"]
    verifiable = regression = open_cases = 0
    for members in skill_groups(skill, rows, groups):
        if not admission_gate.group_verifiable(members):
            continue
        verifiable += 1
        if any(admission_gate.has_fix_commit(m) for m in members):
            regression += 1
        elif any(admission_gate.is_open_candidate(m) for m in members):
            open_cases += 1
    mine = [h for h in history or [] if h.get("skill") in (None, skill)]
    known_good = sum(1 for h in mine if h.get("downstream_used") and not h.get("corrected"))
    known_bad = sum(1 for h in mine if h.get("corrected")) + sum(1 for r in rows if r.get("trace"))
    return {
        "skill": skill,
        "usable_corrections": len(rows),
        "rows_by_status": dict(sorted(status.items())),
        "applied_with_merged_sha": sum(1 for r in applied if r.get("merged_sha")),
        "applied_with_applied_quote": sum(1 for r in applied if r.get("applied_quote")),
        "verifiable_groups": verifiable,
        "projected_regression_cases": regression,
        "projected_open_cases": open_cases,
        "known_good_sources": known_good,
        "known_bad_sources": known_bad,
        "regression_bar_reachable": regression >= REGRESSION_BAR,
        "calibration_bars_reachable": known_bad >= CALIBRATION_BAR and known_good >= CALIBRATION_BAR,
    }


def build_report(rows, groups=None, history=None, shared_root=None):
    counts = eval_eligibility.usable_counts(rows)
    skills = {s for s, n in counts.items() if n >= config.EVAL_ELIGIBLE_MIN_CORRECTIONS} | skills_with_eval(shared_root)
    return [report_skill(s, rows, groups, history) for s in sorted(skills)]


def render(report):
    head = ["skill", "usable", "status", "merged_sha", "quote", "groups_ok", "regr", "open", "good", "bad", "regr>=10", "calib 5/5"]
    lines = [" | ".join(head)]
    for r in report:
        status = ",".join(f"{k}={v}" for k, v in r["rows_by_status"].items()) or "-"
        lines.append(" | ".join(str(x) for x in (
            r["skill"], r["usable_corrections"], status, r["applied_with_merged_sha"], r["applied_with_applied_quote"],
            r["verifiable_groups"], r["projected_regression_cases"], r["projected_open_cases"], r["known_good_sources"],
            r["known_bad_sources"], "yes" if r["regression_bar_reachable"] else "no",
            "yes" if r["calibration_bars_reachable"] else "no")))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Benchmark readiness per skill. Read-only, no model calls.")
    ap.add_argument("learnings")
    ap.add_argument("--groups", default=None)
    ap.add_argument("--history", default=None)
    ap.add_argument("--shared-root", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", default=None, help="write the report here (the only file this script writes)")
    args = ap.parse_args(argv)
    rows = eval_eligibility.load_rows(args.learnings)
    groups = load_json_list(args.groups, "groups") if args.groups else None
    history = load_json_list(args.history) if args.history else None
    report = build_report(rows, groups, history, args.shared_root)
    text = json.dumps(report, indent=2) if args.json else render(report)
    if args.out:
        Path(args.out).write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
