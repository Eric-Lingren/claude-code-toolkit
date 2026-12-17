#!/usr/bin/env python3
"""eval_rebuild.py: rebuild one skill's eval.json from its real corrections.

What: rebuild(skill, rows, models, ...) runs the whole flow for one skill and returns a report; the order matters:
  1. Tag each correction by kind (eval_eligibility.classify). The skill must be eligible.
  2. Group them (mistake_grouping.group_skill, independent checker). The one grouping summary is written to
     grouping.txt in the packets dir and models.confirm_grouping(summary) answers y/n. On n nothing more happens
     and no eval.json is written.
  3. Cheap checks first, per group: verifiability (a fix commit, or a recorded dotfiles_sha or dotfiles_base_sha
     commit still in the repo) before the test case is written; then one test case (test_case_builder.build_test_case) plus drafted test case assertions, each checked by
     eval_case.check_case; then the gate (admission_gate.admit) runs the before-fix version first and stops a case that
     already passes (redraft) without the after run. Only admitted cases stay. The report's steps lists how many cases
     each step removed and estimated_saved_usd the rough cost avoided. staged_vote orders judging: scripted check
     first, then one judge, and three only on a split.
     Test case assertions are reported as a count summary only, never one by one.
  4. General assertions: validity check (contract-format skills, backed by validity corrections), the consistency
     templates (kept only when a coherence correction backs them), and drafted general assertions.
  5. General assertion review packet (general_assertions.json, general_assertions.txt): every general assertion with its
     wording, kind and the real corrections behind it. models.review_general(packet) returns decisions
     {name: {"action": "keep"|"edit"|"drop", "description": "..."}}; absent means keep.
  6. Calibration sets (calibration.json, sanitized; filled from real history via models.history, snapshotted with the
     test case inputs under cases/ so a deleted transcript does not matter; either set empty raises RebuildError before
     eval.json is written; a set under 5 entries is listed in report calibration_small) and, when a judge is given, the judge check; the 20-verdict
     spot-check sample (spot_check.json) from models.run_cases(doc). A failed judge call or spot-check run raises
     RebuildError.
  7. The held-out split is stamped per case by the builder. The document is validated, then written at a fresh
     version (previous version + 1; the old file is kept as eval.v<N>.json). A rebuilt document starts a new trend
     line: it carries trend_line equal to its version.
  Trust record (judge_trust.json in the packets dir): the judge check result is written only after eval.json is. A
  rebuild of an eligible skill that stops on any error or interrupt writes trusted false with the reason instead, so no
  earlier trusted record survives it. A declined grouping leaves the record alone.
  Canary (limit_groups and/or only_rows): only_rows keeps the groups holding one of those learning ids (an id no group
  holds raises RebuildError); limit_groups keeps the first N of them that are verifiable. The run stops after the gate:
  report status "canary", drafted lists each built case (group, members, prompt, context, guards_against, outcome "admitted" or the
  skip reason) and canary.json in the packets dir holds the same. No general assertions, calibration, eval.json or
  trust record is written, and a failed canary leaves the trust record alone.
  Every packet and the eval document are written through write_packet_text / write_packet_json, which run free text
  through test_case_builder.sanitize_output (scrub_check.py verifies the runs dir afterwards).
  Cut rule: an assertion of either scope with no correction kind, or with no real correction id (one of this skill's
  usable corrections), is cut, and the cut is listed in the report.
  Models (all injectable) is an object with: grouper, checker, rewriter, draft_assertions(skill, group, scenario, rows),
  draft_general(skill, rows_by_kind), runner(case, ref), calibrate(skill, cases, rows), judge(input, output, assertion)
  (optional), run_cases(doc) (optional), confirm_grouping(summary), review_general(packet). make_models(...) builds the
  real ones (claude -p); tests pass fakes.
CLI: eval_rebuild.py <skill> --out-dir DIR --runner-cmd CMD [--learnings FILE] [--packets-dir DIR]
  [--grouping-answer y|n|ask] [--review-file FILE] [--setup-id ID] [--limit-groups N] [--only-rows ID,...]. Writes the packets to files and pauses for the
  grouping y/n (ask reads stdin; y or n answers it without a prompt, for tests and AFK runs). --runner-cmd gets
  {"case", "ref"} as JSON on stdin and prints {"passed": true|false}; case_runner.py --skill <skill> is that command
  (it runs the case on the skill as of the ref, no checkout). The CLI also wires the calibration judge and the
  spot-check run through case_runner. Exit 0 written (or canary done), 1 grouping declined, 2 error (one "error:" line on stderr).
  Cost: the CLI sets LANE_COST_FILE (lane_cost.py) to lane-cost.jsonl and CASE_RUNNER_USAGE_LOG (case_runner.py) to
  case-runner-usage.jsonl in the packets dir, each only when the caller did not set it; both are git-ignored. However the
  run ends, this run's total USD and call count (earlier lines in those files left out) go to stderr as one line.
"""
import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", HERE / "config.py")
eval_eligibility = load_module("eval_eligibility", HERE / "eval_eligibility.py")
mistake_grouping = load_module("mistake_grouping", HERE / "mistake_grouping.py")
test_case_builder = load_module("test_case_builder", HERE / "test_case_builder.py")
admission_gate = load_module("admission_gate", HERE / "admission_gate.py")
contract_validity = load_module("contract_validity", HERE / "contract_validity.py")
judge_calibration = load_module("judge_calibration", HERE / "judge_calibration.py")
eval_case = load_module("eval_case", HERE / "eval_case.py")
eval_checks = eval_case.eval_checks
lane_cost = load_module("lane_cost", HERE / "lane_cost.py")
case_runner = load_module("case_runner", HERE / "case_runner.py")

TEMPLATES_FILE = HERE.parent.parent / "skills" / "improve-skill-benchmarks" / "resources" / "builtin-assertions.md"
ASSERTION_PROMPT = HERE / "rebuild_assertion_prompt.md"
GENERAL_PROMPT = HERE / "rebuild_general_prompt.md"
CALIBRATION_PROMPT = HERE / "rebuild_calibration_prompt.md"
MAX_CORRECTIONS_SHOWN = 3
MAX_TEMPLATE_CORRECTIONS = 3
USAGE_LOG_NAME = "case-runner-usage.jsonl"
NAME_RE = eval_case.NAME_RE
# load_module runs a fresh copy each time, so the rewriter's ClaudeCallError is not the grouper's and drafters' class.
CLAUDE_CALL_ERRORS = tuple(m.validator_stage.ClaudeCallError for m in (mistake_grouping, test_case_builder.mistake_grouping))


class RebuildError(RuntimeError):
    """The rebuild cannot continue (skill not eligible, invalid result)."""


def templates(path=TEMPLATES_FILE):
    """The consistency assertion templates (a JSON block in builtin-assertions.md) as dicts."""
    block = re.search(r"```json\s*\n(.*?)```", Path(path).read_text(), re.S)
    return json.loads("[" + block.group(1) + "]") if block else []


def skill_rows(skill, rows):
    return [r for r in rows if r.get("improves") == skill and eval_eligibility.is_skill_correction(r)
            and eval_eligibility.is_usable(r)]


def cut_reason(assertion, real_ids):
    """Why an assertion is cut, or None. Needs a known correction kind and at least one real correction id."""
    if not isinstance(assertion, dict):
        return "not an object"
    kind = assertion.get("correction_kind")
    if not isinstance(kind, str) or kind not in eval_eligibility.KINDS:
        return "no known correction kind"
    ids = assertion.get("correction_ids")
    if not isinstance(ids, list) or not any(isinstance(i, str) and i in real_ids for i in ids):
        return "no real correction"
    return None


def clean_ids(assertion, real_ids):
    return list(dict.fromkeys(i for i in assertion["correction_ids"] if isinstance(i, str) and i in real_ids))


def unique_name(name, taken):
    base = name if isinstance(name, str) and NAME_RE.fullmatch(name) else "assertion"
    out, n = base, 1
    while out in taken:
        n += 1
        out = f"{base}_{n}"
    taken.add(out)
    return out


def case_summary(cases):
    """Test case assertions as a summary only: counts per kind, never one by one."""
    by_kind = {}
    for c in cases:
        by_kind[c["kind"]] = by_kind.get(c["kind"], 0) + len(c["assertions"])
    return {"cases": len(cases), "assertions": sum(by_kind.values()), "by_kind": by_kind}


def open_summary(open_cases):
    """Open cases (no fix yet) reported on their own line: count, count per correction kind, held-out/tuning split.
    Never counted as regression cases."""
    by_kind = {}
    for o in open_cases or []:
        sc = o.get("scenario") or {}
        k = by_kind.setdefault(sc.get("correction_kind") or "unknown", {"open": 0, "held_out": 0, "tuning": 0})
        k["open"] += 1
        k["held_out" if sc.get("held_out") is True else "tuning"] += 1
    return {"open": len(open_cases or []), "held_out": sum(v["held_out"] for v in by_kind.values()),
            "tuning": sum(v["tuning"] for v in by_kind.values()), "by_kind": by_kind}


def general_packet(skill, assertions, rows_by_id):
    items = []
    for a in assertions:
        items.append({"name": a["name"], "wording": a["description"], "kind": a["correction_kind"],
                      "corrections": [{"id": i, "problem": rows_by_id[i].get("problem"), "lesson": rows_by_id[i].get("lesson")}
                                      for i in a["correction_ids"]],
                      "options": ["keep", "edit", "drop"]})
    return {"skill": skill, "assertions": items}


def render_packet(packet):
    lines = [f"General assertion review for {packet['skill']}: {len(packet['assertions'])} assertions. keep, edit or drop each."]
    for n, a in enumerate(packet["assertions"], 1):
        lines.append(f"{n}. {a['name']} [{a['kind']}]: {a['wording']}")
        for c in a["corrections"][:MAX_CORRECTIONS_SHOWN]:
            lines.append(f"     {c['id']}: {' '.join(str(c['problem'] or '').split())}")
    return "\n".join(lines) + "\n"


def write_text(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


TEXT_KEYS = {"description", "wording", "problem", "lesson", "input", "output", "assertion", "text", "content", "reason", "rationale"}


def scrub_packet_obj(obj, dotfiles=False, names=()):
    """obj with every free-text field run through test_case_builder.sanitize_output; ids, names and checks stay as they are."""
    if isinstance(obj, dict):
        return {k: (test_case_builder.sanitize_output(v, dotfiles, names) if k in TEXT_KEYS and isinstance(v, str)
                    else scrub_packet_obj(v, dotfiles, names)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub_packet_obj(v, dotfiles, names) for v in obj]
    return obj


def write_packet_text(path, text, dotfiles=False, names=()):
    """Write a review packet text file, only through the scrubber."""
    write_text(path, test_case_builder.sanitize_output(text, dotfiles, names))


def write_packet_json(path, obj, dotfiles=False, names=()):
    """Write a review packet or eval document as JSON, only through the scrubber."""
    write_json(path, scrub_packet_obj(obj, dotfiles, names))


def write_json(path, obj):
    write_text(path, json.dumps(obj, indent=2, ensure_ascii=False) + "\n")


def apply_review(assertions, decisions):
    """(kept assertions, dropped names). edit swaps in a non-empty new description."""
    kept, dropped = [], []
    for a in assertions:
        d = (decisions or {}).get(a["name"]) or {}
        action = d.get("action", "keep")
        if action == "drop":
            dropped.append(a["name"])
            continue
        if action == "edit":
            text = d.get("description")
            if not isinstance(text, str) or not text.strip():
                raise RebuildError(f"edit of {a['name']} has no description")
            a = dict(a, description=text.strip())
        elif action != "keep":
            raise RebuildError(f"unknown review action {action!r} for {a['name']}")
        kept.append(a)
    return kept, dropped


# Rough cost per model call or case run, in USD, used only for the "estimated cost saved" line of the report.
# Each step lists what a case removed at that step never needed (writer = test case writer + assertion drafter).
STEP_COSTS = {"writer_call": 0.05, "drafter_call": 0.05, "case_run": 0.10, "judge_call": 0.02}
STEP_SAVES = {
    "unverifiable": {"writer_call": 1, "drafter_call": 1, "case_run": 2},
    "redraft_before": {"case_run": 1},
}


def new_steps():
    return {k: {"removed": 0, "saved_usd": 0.0} for k in STEP_SAVES}


def count_removed(steps, step):
    steps[step]["removed"] += 1
    steps[step]["saved_usd"] = round(steps[step]["removed"] * sum(STEP_COSTS[k] * n for k, n in STEP_SAVES[step].items()), 4)


def staged_vote(first, rest, expected=None, scripted=None):
    """One verdict, cheapest route first. scripted() -> bool|None decides alone when it returns a bool (no judge call).
    Otherwise first() runs one judge; when it agrees with expected it decides (the other two are never called).
    On a split (or when nothing is expected to agree with) rest() runs the other two and 2 of 3 decide.
    Returns {"verdict": bool, "calls": judge calls made, "split": bool}."""
    if scripted is not None:
        result = scripted()
        if result is not None:
            return {"verdict": bool(result), "calls": 0, "split": False}
    one = bool(first())
    if expected is not None and one == bool(expected):
        return {"verdict": one, "calls": 1, "split": False}
    votes = [one] + [bool(v) for v in rest()]
    return {"verdict": sum(votes) >= 2, "calls": len(votes), "split": True}


def with_kinds(members, fallback):
    """Member rows for the assertion drafter, each with a known correction_kind: the stored one, else the word match
    (eval_eligibility.classify). A row that sorts to no known kind takes the test case's kind."""
    out = []
    for r in members:
        kind = eval_eligibility.classify(r)[0]
        out.append({**r, "correction_kind": kind if kind in eval_eligibility.KINDS else fallback})
    return out


def select_groups(groups, rows_by_id, only_rows=None, limit_groups=None):
    """Canary selection: groups holding one of only_rows, then the first limit_groups of them that are verifiable."""
    if only_rows:
        held = {i for g in groups for i in g["member_ids"]}
        missing = [i for i in only_rows if i not in held]
        if missing:
            raise RebuildError("no group holds learning " + ", ".join(missing))
        groups = [g for g in groups if set(g["member_ids"]) & set(only_rows)]
    if limit_groups:
        verifiable = [g for g in groups
                      if admission_gate.pick_member([rows_by_id[i] for i in g["member_ids"] if i in rows_by_id]) is not None]
        groups = verifiable[:limit_groups]
    return groups


def canary_drafted(drafted, cases, skipped):
    """Each drafted case with its outcome: admitted, or the reason it was skipped."""
    admitted = {c["group_id"] for c in cases}
    reasons = {s["group_id"]: s["reason"] for s in skipped}
    return [{**d, "outcome": "admitted" if d["group_id"] in admitted else reasons.get(d["group_id"], "unknown")}
            for d in drafted]


def build_cases(skill, groups, rows, models, doc, rows_by_id, real_ids, cut, skipped, names=None, reader=None, home=None, steps=None, open_cases=None, drafted=None):
    """Admitted test cases for the groups; fills cut (assertions) and skipped (whole cases) with reasons.
    Order per group, cheapest first: verifiable (a fix commit or recorded state) before the writer runs; the before run
    before the after run (admission_gate.admit stops a case that already passes). steps collects how many each removed."""
    cases = []
    taken = set()
    steps = new_steps() if steps is None else steps
    for group in groups:
        gid = group["group_id"]
        extra = {} if reader is None else {"reader": reader}
        try:
            by_id = {r["id"]: r for r in rows}
            chosen = admission_gate.pick_member([by_id[i] for i in group["member_ids"] if i in by_id])
            if chosen is None:
                count_removed(steps, "unverifiable")
                skipped.append({"group_id": gid, "reason": "gate unverifiable: no fixing commit and no recorded state to check against"})
                continue
            built = test_case_builder.build_test_case(skill, group, rows, models.rewriter, doc=doc, names=names, home=home, member=chosen, **extra)
        except test_case_builder.BuildError as exc:
            skipped.append({"group_id": gid, "reason": str(exc)})
            continue
        scenario = built["scenario"]
        if drafted is not None:
            drafted.append({"group_id": gid, "member_ids": list(group["member_ids"]), "scenario": scenario["name"],
                            "prompt": scenario.get("prompt"), "context": scenario.get("context"),
                            "guards_against": scenario.get("guards_against")})
        newest = rows_by_id[built["member_id"]]
        members = [rows_by_id[i] for i in group["member_ids"] if i in rows_by_id]
        kept = []
        for a in models.draft_assertions(skill, group, scenario, with_kinds(members, scenario["correction_kind"])) or []:
            why = cut_reason(a, real_ids)
            if why:
                cut.append({"scope": "test_case", "group_id": gid, "name": a.get("name") if isinstance(a, dict) else None, "reason": why})
                continue
            kept.append({**a, "scope": "test_case", "scenario": scenario["name"], "correction_ids": clean_ids(a, real_ids),
                         "name": unique_name(a.get("name"), taken)})
        if not kept:
            skipped.append({"group_id": gid, "reason": "no assertion survived the cut rule"})
            continue
        case = {"scenario": scenario, "assertions": kept}
        errors = eval_case.check_case(case, {"scenarios": doc["scenarios"], "assertions": []}, known_ids=real_ids | {gid})
        if errors:
            skipped.append({"group_id": gid, "reason": "invalid case: " + "; ".join(errors[:3])})
            continue
        try:
            verdict = admission_gate.admit(case, newest, models.runner)
        except RebuildError as exc:
            skipped.append({"group_id": gid, "reason": f"runner failed: {exc}"})
            continue
        if verdict["verdict"] == "open":
            # Known failure not fixed yet: reported, not added to the eval, not counted as a regression case.
            if open_cases is not None:
                # Same split rule as regression cases, balanced within the kind among the open cases so far.
                scenario = {**scenario, "held_out": eval_case.held_out_side(
                    scenario.get("source_id"), scenario.get("name"),
                    {"scenarios": [o["scenario"] for o in open_cases]}, scenario.get("correction_kind"))}
                open_cases.append({"group_id": gid, "member_id": built["member_id"], "scenario": scenario, "gate": verdict})
            skipped.append({"group_id": gid, "reason": f"gate open: {verdict['reason']}"})
            continue
        if not verdict["admitted"]:
            if verdict["verdict"] == "redraft":
                count_removed(steps, "redraft_before")
            skipped.append({"group_id": gid, "reason": f"gate {verdict['verdict']}: {verdict['reason']}"})
            continue
        doc["scenarios"] = doc["scenarios"] + [scenario]
        doc["assertions"] = doc["assertions"] + kept
        cases.append({"group_id": gid, "kind": built["kind"], "scenario": scenario, "assertions": kept,
                      "member_id": built["member_id"], "gate": verdict})
    return cases


def general_assertions(skill, rows, models, real_ids, cut, taken):
    """Validity check, consistency templates and drafted general assertions that pass the cut rule."""
    by_kind = {}
    for r in rows:
        by_kind.setdefault(eval_eligibility.classify(r)[0], []).append(r)
    out = []

    def add(a, source):
        why = cut_reason(a, real_ids)
        if why:
            cut.append({"scope": "general", "name": a.get("name") if isinstance(a, dict) else None, "reason": why, "source": source})
            return
        item = {k: v for k, v in a.items() if k != "scenario"}
        item.update(scope="general", correction_ids=clean_ids(a, real_ids), name=unique_name(a.get("name"), taken))
        out.append(item)

    if skill in eval_eligibility.CONTRACT_SKILLS:
        ids = [r["id"] for r in by_kind.get("validity", [])][:MAX_TEMPLATE_CORRECTIONS]
        add({"name": "valid_contract_output", "description": f"Output validates against the {skill} contract schema.",
             "correction_kind": "validity", "correction_ids": ids, "check": contract_validity.validity_check(skill)}, "validity")
    ids = [r["id"] for r in by_kind.get("coherence", [])][:MAX_TEMPLATE_CORRECTIONS]
    for t in templates():
        add({**t, "correction_kind": "coherence", "correction_ids": ids}, "template")
    for a in models.draft_general(skill, by_kind) or []:
        add(a, "drafted")
    return out


def next_version(path):
    """Version of the document about to be written: previous + 1 (1 when none)."""
    try:
        return int(json.loads(Path(path).read_text()).get("version") or 0) + 1
    except (OSError, ValueError, AttributeError):
        return 1


def one_line(exc):
    return " ".join(str(exc).split())


def rebuild(skill, rows, models, out_dir, packets_dir=None, prior=(), names=None, reader=None, home=None,
            setup_id="rebuild", events=None, seed=None, limit_groups=None, only_rows=None):
    out_dir, packets_dir = Path(out_dir), Path(packets_dir or out_dir)
    if skill not in eval_eligibility.build_report(rows, prior=prior)["eligible"]:
        raise RebuildError(f"{skill} is not eligible for an eval")
    try:
        return _rebuild_eligible(skill, rows, models, out_dir, packets_dir, names, reader, home, setup_id, events, seed,
                                 limit_groups, only_rows)
    except BaseException as exc:  # an interrupt must not leave an earlier trusted record either
        if limit_groups or only_rows:
            raise  # a canary never writes a trust record
        reason = test_case_builder.sanitize_output(f"{type(exc).__name__}: {one_line(exc)}", False, names or ())
        judge_calibration.record_trust(packets_dir, setup_id, {"trusted": False, "reason": reason})
        raise


def _rebuild_eligible(skill, rows, models, out_dir, packets_dir, names, reader, home, setup_id, events, seed,
                      limit_groups=None, only_rows=None):
    report = {"skill": skill, "written": False, "status": None, "cut": [], "skipped": []}
    mine = skill_rows(skill, rows)
    rows_by_id = {r["id"]: r for r in mine}
    real_ids = set(rows_by_id)
    kinds = [eval_eligibility.classify(r)[0] for r in mine]
    report["kinds"] = {k: kinds.count(k) for k in sorted(set(kinds))}
    grouping = mistake_grouping.group_skill(skill, mine, models.grouper, models.checker, events=events)
    summary = mistake_grouping.summary_view(grouping)
    dotfiles = bool(mine) and all(test_case_builder.about_dotfiles(r) for r in mine)
    names = names or ()
    write_packet_text(packets_dir / "grouping.txt", summary + "\n", dotfiles, names)
    report["grouping_summary"] = summary
    if not models.confirm_grouping(summary):
        report["status"] = "grouping_declined"
        return report
    doc = {"scenarios": [], "assertions": []}
    steps = report["steps"] = new_steps()
    canary = bool(limit_groups or only_rows)
    groups = select_groups(grouping["groups"], rows_by_id, only_rows, limit_groups) if canary else grouping["groups"]
    drafted = [] if canary else None
    cases = build_cases(skill, groups, mine, models, doc, rows_by_id, real_ids, report["cut"], report["skipped"],
                        names=names, reader=reader, home=home, steps=steps,
                        open_cases=report.setdefault("open_cases", []), drafted=drafted)
    if canary:
        report.update(status="canary", groups=len(groups), cases=case_summary(cases),
                      drafted=canary_drafted(drafted, cases, report["skipped"]))
        write_packet_json(packets_dir / "canary.json", {k: report[k] for k in ("groups", "cases", "drafted", "skipped")},
                          dotfiles, names)
        return report
    if not cases:
        raise RebuildError("no test case survived (skipped: " + "; ".join(f"{s['group_id']}: {s['reason']}" for s in report["skipped"][:3]) + ")")
    taken = {a["name"] for a in doc["assertions"]}
    general = general_assertions(skill, mine, models, real_ids, report["cut"], taken)
    packet = general_packet(skill, general, rows_by_id)
    write_packet_json(packets_dir / "general_assertions.json", packet, dotfiles, names)
    write_packet_text(packets_dir / "general_assertions.txt", render_packet(packet), dotfiles, names)
    general, dropped = apply_review(general, models.review_general(packet) or {})
    report["general_dropped"] = dropped
    cal_path = judge_calibration.calibration_path(packets_dir)
    calibration = judge_calibration.load_calibration(cal_path)
    if models.history is not None:
        filled = judge_calibration.fill_from_history(calibration, models.history(skill, mine) or [], dotfiles=dotfiles, names=names)
        report["calibration_skipped"] = filled["skipped"]
    for which, entries in (models.calibrate(skill, cases, mine) or {}).items():
        for e in entries:
            if any(x.get("id") == e["id"] for s in judge_calibration.SETS for x in calibration.get(s) or []):
                continue
            judge_calibration.add_entry(calibration, which, e["id"], e["input"], e["output"], e["assertion"],
                                        dotfiles=bool(e.get("dotfiles")) or dotfiles, names=names)
    # Snapshot the calibration outputs and the test case inputs now: transcripts age out.
    judge_calibration.save_calibration(cal_path, calibration)
    for c in cases:
        write_packet_json(packets_dir / "cases" / f"{c['group_id']}.json", {"scenario": c["scenario"]}, dotfiles, names)
    report["calibration"] = judge_calibration.set_sizes(calibration)
    empty = [s for s, n in report["calibration"].items() if n == 0]
    if empty:
        report["status"] = "calibration_empty"
        raise RebuildError("calibration set empty (" + ", ".join(empty) + "): no real history for it; eval.json not written")
    report["calibration_small"] = judge_calibration.small_sets(calibration)
    judged = None
    if models.judge is not None:
        try:
            judged = judge_calibration.check_judge(models.judge, calibration)
        except Exception as exc:
            raise RebuildError(f"calibration judge failed: {one_line(exc)}") from exc
    final = {"version": next_version(out_dir / "eval.json"), "scenarios": doc["scenarios"],
             "assertions": doc["assertions"] + general}
    final["trend_line"] = final["version"]
    results = {"cases": []}
    if models.run_cases is not None:
        try:
            results = models.run_cases(final)
        except Exception as exc:
            raise RebuildError(f"spot-check run failed: {one_line(exc)}") from exc
    sample = judge_calibration.sample_verdicts(results, seed=seed)
    write_packet_json(packets_dir / "spot_check.json", {"count": len(sample), "verdicts": sample}, dotfiles, names)
    errors = eval_checks.validate_eval(final)
    if errors:
        raise RebuildError("rebuilt document is invalid: " + "; ".join(errors[:5]))
    target = out_dir / "eval.json"
    if target.is_file():
        write_text(out_dir / f"eval.v{final['version'] - 1}.json", target.read_text())
    write_packet_json(target, final, dotfiles, names)
    report["open_summary"] = open_summary(report["open_cases"])
    write_packet_json(packets_dir / "open_cases.json",
                      {"scenarios": [o["scenario"] for o in report["open_cases"]]}, dotfiles, names)
    report["estimated_saved_usd"] = round(sum(v["saved_usd"] for v in steps.values()), 4)
    report.update(status="written", written=True, version=final["version"], cases=case_summary(cases),
                  general=len(general), held_out=sum(1 for s in final["scenarios"] if s.get("held_out")),
                  tuning=sum(1 for s in final["scenarios"] if not s.get("held_out")),
                  spot_check=len(sample))
    # Last, so a rebuild that stops anywhere above never leaves a trusted record.
    if judged is not None:
        report["trust"] = judge_calibration.record_trust(packets_dir, setup_id, judged)
    return report


class Models:
    """Bundle of the injectable model calls; see the module doc."""

    def __init__(self, grouper, checker, rewriter, draft_assertions, draft_general, runner, calibrate,
                 confirm_grouping, review_general, judge=None, run_cases=None, history=None):
        self.grouper, self.checker, self.rewriter = grouper, checker, rewriter
        self.draft_assertions, self.draft_general, self.runner, self.calibrate = draft_assertions, draft_general, runner, calibrate
        self.confirm_grouping, self.review_general = confirm_grouping, review_general
        self.judge, self.run_cases = judge, run_cases
        self.history = history  # (skill, rows) -> history records for judge_calibration.fill_from_history; optional


def shell_runner(cmd):
    def run(case, ref):
        proc = subprocess.run(cmd, shell=True, input=json.dumps({"case": case, "ref": ref}), text=True, capture_output=True)
        if proc.returncode:
            raise RebuildError(f"runner exited {proc.returncode}: {proc.stderr[-300:]}")
        return bool(json.loads(proc.stdout).get("passed"))
    return run


def make_models(grouping_answer, review, runner_cmd, skill=None, repo=None, names=(), history_file=None):
    """Real models (claude -p) for the CLI. grouping_answer: y, n or ask. review: decisions dict.
    With skill, the calibration judge (3 isolated runs, 2 of 3) and the spot-check run (the skill as it is now over the
    new document) are wired through case_runner; without it both stay off."""
    grouper, checker = mistake_grouping.make_agents()

    a_agent = mistake_grouping.role_agent(ASSERTION_PROMPT, config.ASSERTION_DRAFT_MODEL)
    g_agent = mistake_grouping.role_agent(GENERAL_PROMPT, config.ASSERTION_DRAFT_MODEL)
    c_agent = mistake_grouping.role_agent(CALIBRATION_PROMPT, config.CALIBRATION_MODEL)

    def confirm(summary):
        if grouping_answer in ("y", "n"):
            return grouping_answer == "y"
        print(summary)
        return input("Use this grouping? [y/n] ").strip().lower().startswith("y")

    judge = run_cases = None
    if skill:
        claude = os.environ.get("CLAUDE_BIN", "claude")
        timeout = config.BENCHMARK_TIMEOUT_SECONDS
        judge = case_runner.judge_callable(claude, timeout)
        run_cases = lambda doc: case_runner.run_doc(skill, doc, repo or HERE.parent.parent.parent, claude, timeout, names=names)  # noqa: E731
    return Models(
        grouper, checker, test_case_builder.make_rewriter(),
        lambda skill, group, scenario, rows: (a_agent({"skill": skill, "group": group, "scenario": scenario, "corrections": rows, "kinds": list(eval_eligibility.KINDS)}) or {}).get("assertions"),
        lambda skill, by_kind: (g_agent({"skill": skill, "corrections_by_kind": by_kind, "kinds": list(eval_eligibility.KINDS)}) or {}).get("assertions"),
        shell_runner(runner_cmd),
        lambda skill, cases, rows: c_agent({"skill": skill, "cases": cases, "corrections": rows}) or {},
        confirm, lambda packet: review, judge=judge, run_cases=run_cases,
        history=(lambda skill, rows: json.loads(Path(history_file).read_text())) if history_file else None)


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _new_costs(path, start):
    """USD of each call recorded in the file after byte offset start (lane lines carry usd, usage lines cost_usd)."""
    try:
        with open(path, "rb") as handle:
            handle.seek(start)
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    costs = []
    for line in lines:
        try:
            rec = json.loads(line)
            usd = rec.get("usd", rec.get("cost_usd"))
        except (ValueError, AttributeError):
            continue
        costs.append(usd if isinstance(usd, (int, float)) else 0.0)
    return costs


@contextlib.contextmanager
def cost_tracking(logs_dir):
    """Both cost log variables set (caller's values win) for the block; on any exit print this run's total to stderr.
    Must wrap make_models: the agent commands take --output-format json only if LANE_COST_FILE is set then."""
    logs_dir = Path(logs_dir).resolve()
    paths, added = [], []
    for var, name in ((lane_cost.COST_FILE_ENV, lane_cost.COST_FILE_NAME), (case_runner.USAGE_LOG_ENV, USAGE_LOG_NAME)):
        if not os.environ.get(var):
            logs_dir.mkdir(parents=True, exist_ok=True)  # the first call is recorded before any packet is written
            os.environ[var] = str(logs_dir / name)
            added.append(var)
        paths.append(os.environ[var])
    starts = [_size(p) for p in paths]
    try:
        yield
    finally:
        costs = [usd for path, start in zip(paths, starts) for usd in _new_costs(path, start)]
        for var in added:
            os.environ.pop(var, None)
        sys.stdout.flush()
        print(f"model cost this run: ${sum(costs):.4f} ({len(costs)} model calls)", file=sys.stderr)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Rebuild one skill's eval.json from its corrections.")
    ap.add_argument("skill")
    ap.add_argument("--out-dir", required=True, help="where eval.json is written (the skill's runs dir)")
    ap.add_argument("--learnings", default=str(config.UNIFIED))
    ap.add_argument("--packets-dir", default=None, help="where the review packets go (default: out-dir)")
    ap.add_argument("--grouping-answer", choices=("y", "n", "ask"), default="ask")
    ap.add_argument("--review-file", default=None, help="JSON {assertion name: {action, description}}; default keeps all")
    ap.add_argument("--runner-cmd", required=True, help="gate runner: reads {case, ref} on stdin, prints {passed: bool}")
    ap.add_argument("--history-file", default=None, help="JSON list of calibration history records (see judge_calibration.fill_from_history)")
    ap.add_argument("--setup-id", default="rebuild")
    ap.add_argument("--limit-groups", type=int, default=None,
                    help="canary: at most N verifiable groups; stops after the gate, writes canary.json only")
    ap.add_argument("--only-rows", default=None,
                    help="canary: comma-separated learning ids; only the groups holding them")
    args = ap.parse_args(argv)
    only_rows = [i.strip() for i in args.only_rows.split(",") if i.strip()] if args.only_rows else None
    review = json.loads(Path(args.review_file).read_text()) if args.review_file else {}
    names = test_case_builder.load_names()
    with cost_tracking(args.packets_dir or args.out_dir):
        try:
            rep = rebuild(args.skill, eval_eligibility.load_rows(args.learnings),
                          make_models(args.grouping_answer, review, args.runner_cmd, skill=args.skill, names=names, history_file=args.history_file),
                          args.out_dir, args.packets_dir, setup_id=args.setup_id, names=names,
                          limit_groups=args.limit_groups, only_rows=only_rows)
        except (RebuildError, mistake_grouping.MistakeGroupingError, *CLAUDE_CALL_ERRORS) as exc:
            print(f"error: {one_line(exc)}", file=sys.stderr)
            return 2
        print(json.dumps({k: v for k, v in rep.items() if k != "grouping_summary"}, indent=2))
        return 0 if rep["written"] or rep["status"] == "canary" else 1


if __name__ == "__main__":
    sys.exit(main())
