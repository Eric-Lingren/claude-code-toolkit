#!/usr/bin/env python3
"""eval_onboard.py: one command per stage to give a skill a trusted eval, with the stop rules agreed on for to-tasks.

Stages, run in order. Each paid stage refuses to start until the stage before it said go, unless --force.
  preflight  Free, no model call. benchmark_readiness.report_skill for the skill, plus the expected admitted cases
             (projected regression cases times --admit-rate, default ADMIT_RATE, the to-tasks rebuild yield), a warning
             when the skill reads a pasted source document that test_case_builder.SOURCE_DOC_SCHEMAS does not know, and a
             verdict: ready, or not ready with the next step. Writes runs/<skill>/onboard/preflight.json.
  canary     About 7 USD and 15 to 20 minutes. eval_rebuild.py --limit-groups N (default CANARY_GROUPS) with packets and
             kept gate runs in runs/<skill>/onboard/canary-<stamp>/. No eval, calibration or trust record is written. Then
             diagnose(): each drafted case with its outcome, plus the two faults that cost full rebuilds on to-tasks:
             input refused (the skill stopped at its first step on the case input, on every run) and unpassable checks
             (a check every judge vote failed on both the before and the after run). Verdict go when no case was refused,
             fewer than UNPASSABLE_STOP cases hold an unpassable check, and at least one case was admitted; stop otherwise.
             Writes diagnosis.json in the stage dir and runs/<skill>/onboard/canary-latest.json.
  full       About 0.75 USD per group (35 to 40 USD for 50 groups) and 1.5 hours. Needs canary-latest verdict go.
             eval_rebuild.py over every group, gate runs kept in runs/<skill>/onboard/full-<stamp>/, eval.json written to
             runs/<skill>/. Then decide(): accept (REGRESSION_BAR or more admitted and the judge trusted), needs_ok
             (MIN_ACCEPT up to the bar, judge trusted: the user lowers the bar for this skill or marks the eval
             provisional), or stop (judge untrusted, fewer than MIN_ACCEPT admitted, or the rebuild failed). Writes
             decision.json in the stage dir.
  next       Free. Reruns preflight, then names the stage to run now, its command and its cost (next_plan). Never runs
             a paid stage: /improve-skill-benchmarks shows the plan and runs the stage only on the user's yes.
next_step(skill, shared_root) reads only the saved stage files (no model, no subprocess, no git), for the session-start
  line in lane_status.py: run preflight, apply learnings first, run canary, fix the canary faults, run full, the
  decision's next step, or done.
CLI: eval_onboard.py <skill> preflight|canary|full|next [--force] [--groups N] [--only-rows ID,...] [--history-file FILE]
  [--learnings FILE] [--admit-rate X]. Exit 0 ready/go/accept (next: always 0), 3 needs_ok, 4 not ready/stop, 2 error.
Cost: eval_rebuild.py prints the run's total on stderr; LANE_COST_FILE and CASE_RUNNER_USAGE_LOG point into the stage dir.
Who: the learnings lane, when a skill becomes eligible for an eval.
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("lane_config", HERE / "config.py")
readiness = load_module("benchmark_readiness", HERE / "benchmark_readiness.py")
eval_eligibility = load_module("eval_eligibility", HERE / "eval_eligibility.py")

SHARED = HERE.parent.parent
REPO = SHARED.parent
REGRESSION_BAR = readiness.REGRESSION_BAR
MIN_ACCEPT = 7            # below this a rebuild is not worth accepting even with the user's OK
ADMIT_RATE = 0.22         # to-tasks: about 9 admitted from 40 projected regression cases
CANARY_GROUPS = 6
UNPASSABLE_STOP = 2       # cases with an unpassable check before the canary says stop
USD_PER_GROUP = 0.75
REBUILD = HERE / "eval_rebuild.py"
CASE_RUNNER = HERE / "case_runner.py"
# A skill reads a source document when its **Consumes:** line or frontmatter description names one. Other mentions
# (a skill that produces a task file, a caller named sprout-seed) do not count.
DOC = r"(?:\bseed\b|\bPRD\b|tasks? (?:JSON )?file)"
CONSUMES = re.compile(r"^\*\*Consumes:\*\*.*" + DOC, re.M | re.I)
# The description's first verb takes the document as its object: "Break a seed", "Execute tasks from a tasks JSON file".
DESCRIBES_INPUT = re.compile(r"^description:\s*\w+ (?:\w+ )?(?:from |into )?(?:a|the) " + DOC, re.M | re.I)


def reads_source_doc(skill_md):
    return bool(CONSUMES.search(skill_md or "") or DESCRIBES_INPUT.search(skill_md or ""))
# Openings of an output where the skill stopped at its first step instead of doing the work.
REFUSAL = re.compile(
    r"\bERROR:|hard-refus|(?:did not|didn't|cannot|can't|could not|couldn't) (?:find|see|open|read|access) (?:the|a|any|your) "
    r"(?:file|seed|document|PRD|path)|(?:no|didn't pass a|did not pass a) (?:\w+ )?path|(?:paste|share|provide|choose) "
    r"(?:the|a|one) (?:file|seed|document|source)|no task file was written|didn't (?:create|write|generate) any",
    re.I)


class OnboardError(RuntimeError):
    pass


def runs_dir(skill, shared_root=None):
    return Path(shared_root or SHARED).joinpath(*config.EVAL_RUNS_SUBPATH, skill)


def onboard_dir(skill, shared_root=None):
    return runs_dir(skill, shared_root) / "onboard"


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2) + "\n")


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


# --- preflight -------------------------------------------------------------------------------------------------------

def preflight(skill, rows, history=None, admit_rate=ADMIT_RATE, skill_md=None):
    rep = readiness.report_skill(skill, rows, history=history)
    expected = math.floor(rep["projected_regression_cases"] * admit_rate)
    text = skill_md if skill_md is not None else _read(SHARED / "skills" / skill / "SKILL.md")
    warnings = []
    test_case_builder = load_module("test_case_builder", HERE / "test_case_builder.py")  # heavy: preflight only
    if reads_source_doc(text) and skill not in test_case_builder.SOURCE_DOC_SCHEMAS:
        warnings.append(f"{skill} seems to read a pasted source document (seed, PRD or task file): add its schema to "
                        "test_case_builder.SOURCE_DOC_SCHEMAS first, or its cases stop at the skill's input check")
    eligible = skill in eval_eligibility.compute_eligible(rows)
    steps = []
    if not eligible:
        steps.append(f"not eligible: needs {config.EVAL_ELIGIBLE_MIN_CORRECTIONS} usable corrections, has "
                     f"{rep['usable_corrections']}")
    if expected < MIN_ACCEPT:
        need = math.ceil(MIN_ACCEPT / admit_rate) - rep["projected_regression_cases"]
        steps.append(f"expected admitted cases {expected} < {MIN_ACCEPT}: apply about {need} more of its learnings with "
                     "/improve-skill-learnings (each applied learning gets its own fix commit, merged_sha), then rerun "
                     "preflight")
    if not rep["calibration_bars_reachable"]:
        steps.append(f"calibration sources short (known-good {rep['known_good_sources']}, known-bad "
                     f"{rep['known_bad_sources']}, need {readiness.CALIBRATION_BAR} each): the judge may come out "
                     "untrusted; add history records with --history-file")
    ready = eligible and expected >= MIN_ACCEPT
    return {"skill": skill, "verdict": "ready" if ready else "not_ready", "eligible": eligible, "expected_admitted": expected,
            "admit_rate": admit_rate, "estimated_full_usd": round(rep["verifiable_groups"] * USD_PER_GROUP, 2),
            "warnings": warnings, "next_steps": steps, "readiness": rep}


def _read(path):
    try:
        return Path(path).read_text()
    except OSError:
        return ""


# --- canary diagnosis ------------------------------------------------------------------------------------------------

def gate_runs(run_dir):
    """{scenario name: [gate run records]} from the kept gate runs."""
    out = {}
    for f in sorted(Path(run_dir, "gate").glob("*.json")):
        rec = read_json(f)
        if isinstance(rec, dict) and rec.get("id"):
            out.setdefault(rec["id"], []).append(rec)
    return out


def majority(votes):
    return bool(votes) and sum(1 for v in votes if v) * 2 > len(votes)


def refused(runs):
    """A run stopped at the first step: its output opens with a refusal and no check passed by majority vote. Either
    run refusing breaks the case: a refused before run cannot show the mistake, a refused after run cannot show the fix."""
    for r in runs:
        if REFUSAL.search((r.get("output") or "")[:700]) and \
                not any(majority(a.get("votes") or []) for a in r.get("assertions") or []):
            return True
    return False


def unpassable(runs):
    """Checks that every vote failed on two or more runs (the before and the after run)."""
    if len(runs) < 2:
        return []
    texts = [a.get("assertion") for a in runs[0].get("assertions") or []]
    bad = []
    for t in texts:
        votes = [v for r in runs for a in r.get("assertions") or [] if a.get("assertion") == t for v in a.get("votes") or []]
        if votes and not any(votes):
            bad.append(t)
    return bad


def diagnose(canary, run_dir):
    runs = gate_runs(run_dir)
    cases = []
    for d in canary.get("drafted") or []:
        mine = runs.get(d.get("scenario"), [])
        cases.append({"group_id": d.get("group_id"), "scenario": d.get("scenario"), "outcome": d.get("outcome"),
                      "input_refused": refused(mine), "unpassable_checks": unpassable(mine)})
    admitted = sum(1 for c in cases if c["outcome"] == "admitted")
    refused_n = sum(1 for c in cases if c["input_refused"])
    unpassable_n = sum(1 for c in cases if c["unpassable_checks"])
    reasons = []
    if not cases:
        reasons.append("no case was drafted: read the canary's skipped list")
    if refused_n:
        reasons.append(f"{refused_n} case input(s) refused at the skill's first step: fix the case writer "
                       "(test_case_input_prompt.md, SOURCE_DOC_SCHEMAS) before a full rebuild")
    if unpassable_n >= UNPASSABLE_STOP:
        reasons.append(f"{unpassable_n} cases hold a check no run can pass: fix the assertion writer "
                       "(rebuild_assertion_prompt.md) before a full rebuild")
    if cases and not admitted:
        reasons.append("no case admitted")
    return {"verdict": "stop" if reasons else "go", "drafted": len(cases), "admitted": admitted,
            "redraft": sum(1 for c in cases if str(c["outcome"]).startswith("gate redraft")),
            "input_refused": refused_n, "with_unpassable_check": unpassable_n, "reasons": reasons, "cases": cases}


# --- full rebuild decision -------------------------------------------------------------------------------------------

def decide(exit_code, report, trust):
    if exit_code != 0 or not isinstance(report, dict) or report.get("status") != "written":
        return {"decision": "stop", "admitted": None, "trusted": None,
                "next": "the rebuild did not write eval.json: read err.log in the stage dir before spending again"}
    admitted = (report.get("cases") or {}).get("cases", 0)
    trusted = bool((trust or {}).get("trusted"))
    if not trusted:
        nxt = "judge untrusted: read the failing known-good entries named in judge_trust.json before spending again"
        return {"decision": "stop", "admitted": admitted, "trusted": False, "next": nxt}
    if admitted >= REGRESSION_BAR:
        return {"decision": "accept", "admitted": admitted, "trusted": True, "next": "done: the eval is trusted"}
    if admitted >= MIN_ACCEPT:
        return {"decision": "needs_ok", "admitted": admitted, "trusted": True,
                "next": f"{admitted} admitted, bar {REGRESSION_BAR}: ask the user to lower the bar for this skill or "
                        "mark the eval provisional; no further rebuild"}
    return {"decision": "stop", "admitted": admitted, "trusted": True,
            "next": f"only {admitted} admitted (< {MIN_ACCEPT}): apply more learnings with /improve-skill-learnings, "
                    "then rerun preflight"}


# --- what to run next ------------------------------------------------------------------------------------------------

def latest_full(onboard):
    dirs = sorted(Path(onboard).glob("full-*/decision.json"))
    return read_json(dirs[-1]) if dirs else None


def live_fix_commits(skill, rows):
    """Usable corrections of skill with a fix commit (merged_sha or recovered_sha). Field reads only: no git."""
    return sum(1 for r in rows if r.get("improves") == skill and eval_eligibility.is_skill_correction(r)
               and eval_eligibility.is_usable(r) and readiness.admission_gate.has_fix_commit(r))


def next_step(skill, shared_root=None, onboard=None, rows=None):
    """{"stage", "summary"} from the saved stage files only. stage: preflight, apply, canary, fix, full, decide, done.
    With rows (the learnings), a skill whose saved preflight is missing or not ready is judged on its live count of
    fix commits instead, so applying learnings moves it to canary without a manual preflight."""
    onboard = Path(onboard) if onboard else onboard_dir(skill, shared_root)
    pre = read_json(onboard / "preflight.json")
    canary = read_json(onboard / "canary-latest.json")
    full = latest_full(onboard)
    if full and canary and (onboard / "canary-latest.json").stat().st_mtime <= max(
            p.stat().st_mtime for p in onboard.glob("full-*/decision.json")):
        if full.get("decision") == "accept":
            return {"stage": "done", "summary": f"eval accepted ({full.get('admitted')} cases)"}
        return {"stage": "decide", "summary": full.get("next") or "read the full rebuild's decision.json"}
    if rows is not None and (pre is None or pre.get("verdict") != "ready"):
        fixed = live_fix_commits(skill, rows)
        if math.floor(fixed * ADMIT_RATE) >= MIN_ACCEPT:
            return {"stage": "canary", "summary": f"ready for canary ({fixed} learnings with a fix commit, about 7 USD)"}
        need = math.ceil(MIN_ACCEPT / ADMIT_RATE) - fixed
        return {"stage": "apply", "summary": f"apply about {need} learnings first ({fixed} with a fix commit so far)"}
    if pre is None:
        return {"stage": "preflight", "summary": "run preflight (free)"}
    if pre.get("verdict") != "ready":
        need = re.search(r"apply about (\d+) more", " ".join(pre.get("next_steps") or []))
        text = f"apply about {need.group(1)} learnings first" if need else (pre.get("next_steps") or ["not ready"])[0]
        return {"stage": "apply", "summary": text}
    if canary is None:
        return {"stage": "canary", "summary": "ready for canary (about 7 USD)"}
    if canary.get("verdict") != "go":
        return {"stage": "fix", "summary": "canary said stop: " + ((canary.get("reasons") or ["see canary-latest.json"])[0])[:90]}
    return {"stage": "full", "summary": f"ready for full rebuild (about {pre.get('estimated_full_usd')} USD)"}


def next_plan(skill, args):
    """Fresh preflight, then the stage to run now with its command and cost. Runs nothing paid."""
    rows = eval_eligibility.load_rows(args.learnings)
    history = read_json(args.history_file) if args.history_file else None
    pre = preflight(skill, rows, history=history, admit_rate=args.admit_rate)
    write_json(onboard_dir(skill) / "preflight.json", pre)
    step = next_step(skill)
    cost = {"canary": 7.0, "full": pre["estimated_full_usd"]}.get(step["stage"], 0)
    command = None
    if step["stage"] in ("canary", "full"):
        command = f"python3 {Path(__file__).resolve()} {skill} {step['stage']}"
        if step["stage"] == "full" and args.history_file:
            command += f" --history-file {args.history_file}"
    return dict(step, skill=skill, command=command, estimated_usd=cost, warnings=pre["warnings"],
                next_steps=pre["next_steps"], expected_admitted=pre["expected_admitted"], eligible=pre["eligible"],
                has_eval=config.load_benchmark_doc(skill) is not None)


# --- running eval_rebuild --------------------------------------------------------------------------------------------

def run_rebuild(argv, stage_dir):
    """Run eval_rebuild.py with cost logs in stage_dir; out.log and err.log kept there. Returns the exit code."""
    env = dict(os.environ, LANE_COST_FILE=str(stage_dir / "cost.jsonl"),
               CASE_RUNNER_USAGE_LOG=str(stage_dir / "usage.jsonl"))
    with open(stage_dir / "out.log", "w") as out, open(stage_dir / "err.log", "w") as err:
        return subprocess.run([sys.executable, str(REBUILD), *argv], cwd=REPO, env=env, stdout=out, stderr=err).returncode


def runner_cmd(skill, stage_dir):
    return f"{sys.executable} {CASE_RUNNER} --skill {skill} --run-dir {stage_dir}"


def stamp():
    return time.strftime("%Y%m%d-%H%M")


def tail(path, n=3):
    lines = _read(path).strip().splitlines()
    return lines[-n:]


def stage_canary(skill, args):
    pre = read_json(onboard_dir(skill) / "preflight.json")
    if not args.force and (pre or {}).get("verdict") != "ready":
        raise OnboardError("preflight is not ready (run the preflight stage, or pass --force)")
    stage_dir = onboard_dir(skill) / f"canary-{stamp()}"
    stage_dir.mkdir(parents=True, exist_ok=True)
    argv = [skill, "--out-dir", str(runs_dir(skill)), "--packets-dir", str(stage_dir), "--grouping-answer", "y",
            "--learnings", args.learnings, "--limit-groups", str(args.groups),
            "--runner-cmd", runner_cmd(skill, stage_dir)]
    if args.only_rows:
        argv += ["--only-rows", args.only_rows]
    code = run_rebuild(argv, stage_dir)
    canary = read_json(stage_dir / "canary.json")
    if code != 0 or canary is None:
        raise OnboardError(f"canary rebuild exited {code}: " + " | ".join(tail(stage_dir / "err.log")))
    result = dict(diagnose(canary, stage_dir), skill=skill, stage_dir=str(stage_dir), cost=tail(stage_dir / "err.log", 1))
    write_json(stage_dir / "diagnosis.json", result)
    write_json(onboard_dir(skill) / "canary-latest.json", result)
    return result, 0 if result["verdict"] == "go" else 4


def stage_full(skill, args):
    latest = read_json(onboard_dir(skill) / "canary-latest.json")
    if not args.force and (latest or {}).get("verdict") != "go":
        raise OnboardError("the latest canary did not say go (run the canary stage, or pass --force)")
    stage_dir = onboard_dir(skill) / f"full-{stamp()}"
    stage_dir.mkdir(parents=True, exist_ok=True)
    argv = [skill, "--out-dir", str(runs_dir(skill)), "--grouping-answer", "y", "--learnings", args.learnings,
            "--runner-cmd", runner_cmd(skill, stage_dir)]
    if args.history_file:
        argv += ["--history-file", args.history_file]
    code = run_rebuild(argv, stage_dir)
    report = read_json(stage_dir / "out.log")
    result = dict(decide(code, report, read_json(runs_dir(skill) / "judge_trust.json")), skill=skill,
                  stage_dir=str(stage_dir), exit_code=code, cost=tail(stage_dir / "err.log", 1))
    write_json(stage_dir / "decision.json", result)
    return result, {"accept": 0, "needs_ok": 3}.get(result["decision"], 4)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Give a skill a trusted eval: preflight, canary, full rebuild.")
    ap.add_argument("skill")
    ap.add_argument("stage", choices=("preflight", "canary", "full", "next"))
    ap.add_argument("--force", action="store_true", help="skip the check that the stage before said go")
    ap.add_argument("--groups", type=int, default=CANARY_GROUPS, help="canary: verifiable groups to run")
    ap.add_argument("--only-rows", default=None, help="canary: comma-separated learning ids to pick groups by")
    ap.add_argument("--history-file", default=None, help="calibration history records (preflight counts, full uses)")
    ap.add_argument("--learnings", default=str(config.UNIFIED))
    ap.add_argument("--admit-rate", type=float, default=ADMIT_RATE)
    args = ap.parse_args(argv)
    try:
        if args.stage == "preflight":
            rows = eval_eligibility.load_rows(args.learnings)
            history = read_json(args.history_file) if args.history_file else None
            result = preflight(args.skill, rows, history=history, admit_rate=args.admit_rate)
            write_json(onboard_dir(args.skill) / "preflight.json", result)
            code = 0 if result["verdict"] == "ready" else 4
        elif args.stage == "next":
            result, code = next_plan(args.skill, args), 0
        elif args.stage == "canary":
            result, code = stage_canary(args.skill, args)
        else:
            result, code = stage_full(args.skill, args)
    except OnboardError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
