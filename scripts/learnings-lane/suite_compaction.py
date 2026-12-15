#!/usr/bin/env python3
"""suite_compaction.py: compaction proposal for a regression suite (a skill's eval.json).

What:
  should_propose(run_minutes, case_count)  True when the median of the last config.COMPACTION_RUNS run times passes
                  config.COMPACTION_MEDIAN_MINUTES, or case_count passes config.COMPACTION_MAX_CASES. Exactly at a
                  threshold does not raise one. Fewer than COMPACTION_RUNS runs never trigger the time rule.
  run_minutes     minutes of one run from a run.log.jsonl (wall-clock: max end minus min start).
  redundant_groups  groups of 2+ live regression cases that test the same thing (same correction_kind and same
                  test_case assertions bound by `scenario`: same check, or same description when judge-only). Only redundancy proposes a merge; a case is never proposed for dropping because it
                  always passes, and a case alone in its group is never touched.
  validate_merge  a merged case must fail against each original's pre-fix commit (original["pre_fix_commit"]).
                  runner(case, commit) -> True when the case passed. Any pass, or a missing pre-fix commit, rejects.
  proposals       pending proposals live in config.COMPACTION_PROPOSALS_FILE (state dir) as {"proposals": [{"id", "skill",
                  "originals", "merged"}]}: add_proposal, pending_proposals, resolve(path, id, "y"|"n"). Either answer removes
                  the proposal; the caller applies accept() on y. The digest and session-start line list the pending ones.
  accept          on the user's y: originals get retired: true, the merged case (scenario plus assertions) is added.
                  Validates first (check_case, validate_eval) and raises ValueError on errors.
Tests: scripts/tests/test_suite_compaction.py (injectable runner, no model).
"""
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", HERE / "config.py")


def should_propose(run_minutes, case_count):
    recent = list(run_minutes)[-config.COMPACTION_RUNS:]
    slow = len(recent) >= config.COMPACTION_RUNS and statistics.median(recent) > config.COMPACTION_MEDIAN_MINUTES
    return slow or case_count > config.COMPACTION_MAX_CASES


def run_minutes(log_path, skill):
    """Wall-clock minutes of one run log (a caller passes one file per run).

    Records are the skill's, or carry no skill key (bench_runner cases do not set one). Calls run in parallel, so
    when records carry ended_at the result is max(end) - min(start), start = ended_at - duration_ms. Records
    without ended_at fall back to summing duration_ms (overstates wall-clock when calls overlap).
    """
    try:
        lines = Path(log_path).read_text().splitlines()
    except OSError:
        return 0.0
    total, spans = 0.0, []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or rec.get("skill") not in (None, skill):
            continue
        d, end = rec.get("duration_ms"), rec.get("ended_at")
        if not _num(d):
            continue
        if _num(end):
            spans.append((end - d / 1000, end))
        else:
            total += d
    if spans:
        total += (max(e for _, e in spans) - min(s for s, _ in spans)) * 1000
    return total / 60000


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _live(doc):
    return [s for s in doc.get("scenarios") or [] if isinstance(s, dict) and s.get("source_id") and not s.get("retired")]


def _assertion_key(assertion):
    """What an assertion tests: its check, or its description when it is judge-only (no check)."""
    check = assertion.get("check")
    if check is None:
        return json.dumps({"description": assertion.get("description")}, sort_keys=True)
    return json.dumps({"check": check}, sort_keys=True)


def redundant_groups(doc):
    groups = {}
    for sc in _live(doc):
        keys = sorted(_assertion_key(a) for a in doc.get("assertions") or []
                      if isinstance(a, dict) and a.get("scope") == "test_case" and a.get("scenario") == sc.get("name"))
        if keys:
            groups.setdefault((sc.get("correction_kind"), tuple(keys)), []).append(sc["name"])
    return [names for names in groups.values() if len(names) > 1]


def validate_merge(originals, merged, runner):
    """[] when the merged case fails against every original's pre-fix commit; else the reasons it is rejected."""
    errors = []
    for orig in originals:
        commit = orig.get("pre_fix_commit")
        if not commit:
            errors.append(f"{orig.get('name')}: no pre_fix_commit, merge cannot be checked")
        elif runner(merged, commit):
            errors.append(f"{orig.get('name')}: merged case passes against pre-fix commit {commit}")
    return errors


def accept(doc, original_names, merged):
    """New doc: originals retired, merged case added. merged = {"scenario", "assertions"}.
    Raises ValueError when the merged case fails eval_case.check_case (which bans `command` checks) or the result fails
    eval_checks.validate_eval against doc."""
    # Loaded here, not at import: eval_case reaches into skills/, which the lane hook must not need to start.
    eval_case = load_module("eval_case", HERE / "eval_case.py")
    errors = eval_case.check_case(merged, doc)
    if errors:
        raise ValueError("merged case rejected: " + "; ".join(errors))
    out = dict(doc)
    out["scenarios"] = [dict(s, retired=True) if isinstance(s, dict) and s.get("name") in original_names else s
                        for s in doc.get("scenarios") or []] + [merged["scenario"]]
    out["assertions"] = list(doc.get("assertions") or []) + list(merged["assertions"])
    errors = eval_case.eval_checks.validate_eval(out, previous=doc)
    if errors:
        raise ValueError("merged doc rejected: " + "; ".join(errors))
    return out


def pending_proposals(path):
    """Pending proposals from the state file; a missing or malformed file is empty."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    items = data.get("proposals") if isinstance(data, dict) else None
    return [p for p in items if isinstance(p, dict) and p.get("id")] if isinstance(items, list) else []


def _write(path, proposals):
    config.write_private_atomic(path, json.dumps({"proposals": proposals}, indent=1) + "\n")


def add_proposal(path, proposal):
    """Record a pending proposal ({"id", "skill", "originals", "merged"}); a repeated id replaces the old one."""
    _write(path, [p for p in pending_proposals(path) if p["id"] != proposal["id"]] + [proposal])


def resolve(path, proposal_id, answer):
    """Apply the user's y or n: the proposal leaves the pending list either way. Returns it, or None when not pending."""
    if answer not in ("y", "n"):
        raise ValueError("answer must be y or n")
    found = [p for p in pending_proposals(path) if p["id"] == proposal_id]
    if found:
        _write(path, [p for p in pending_proposals(path) if p["id"] != proposal_id])
    return found[0] if found else None
