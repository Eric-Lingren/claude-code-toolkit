#!/usr/bin/env python3
"""case_runner.py: run one test case against a skill as it was at a git ref, and say whether it passed.

Usage: case_runner.py --skill NAME [--repo DIR] [--claude BIN] [--timeout SECS] [--work-dir DIR] [--run-dir DIR] < {"case", "ref"}
  stdout: {"passed": true|false}. Exit 0 on a verdict, 2 when no verdict can be given (ref or skill missing at the
  ref, claude not found, a harness timeout, an unfinished judge vote). A failure to run is never reported as passed false.
  A skill crash (claude exits non-zero running the skill) is output the user would not accept: {"passed": false}, exit 0,
  crash text in <--run-dir>/cases/<scenario name>.run.json "error". With --run-dir every finished run is also kept at
  <--run-dir>/gate/<scenario name>@<short sha>.json: the output, each assertion's result or judge votes, and the verdict.

What: the runner admission_gate.admit and eval_rebuild's --runner-cmd expect.
  1. SKILL.md of the skill is read with `git show <ref>:claude-code-shared/skills/<skill>/SKILL.md` (falls back to
     skills/<skill>/SKILL.md for older history). Nothing is checked out; the working tree is never touched.
  2. The simulator runs in a temp dir holding that one SKILL.md (ADR-0009), through bench_runner with the benchmark model
     and config.BENCHMARK_CLAUDE_ARGS, exactly as lane_benchmark.scripted_score does.
  3. Each assertion of the case is decided by its scripted check (eval_checks) or by 3 isolated judge runs, 2 of 3 pass
     (eval_score.assertion_outcome). The case passes when every assertion passes.
  Library use (eval_rebuild): evaluate(skill_md, spec, claude, timeout, tmp) scores every scenario of a spec;
  judge_callable(claude, timeout) is the (input, output, assertion) -> bool judge used for calibration;
  run_doc(skill, doc, ...) runs the skill as it is now over a whole eval document for the verdict spot-check.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHARED_ROOT = HERE.parent.parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", HERE / "config.py")
lane_benchmark = load_module("lane_benchmark", HERE / "lane_benchmark.py")
eval_score = load_module("eval_score", HERE / "eval_score.py")
test_case_builder = load_module("test_case_builder", HERE / "test_case_builder.py")
worktree_run = load_module("worktree_run", HERE / "worktree_run.py")
assemble_prompts = lane_benchmark._scoring_modules()[2]
eval_checks = lane_benchmark._scoring_modules()[3]

SKILL_PATHS = ("claude-code-shared/skills/{skill}/SKILL.md", "skills/{skill}/SKILL.md")
JUDGE_VOTES = lane_benchmark.JUDGE_VOTES
ERROR_TAIL = 200
USAGE_LOG_ENV = "CASE_RUNNER_USAGE_LOG"  # when set, every claude run's usage line (bench_runner's run.log.jsonl) is appended here


def _judge_votes(cases, runs_dir, claude, cwd, timeout):
    """{case id: True/False/None} for judge runs. A vote that could not be read is run once more in <runs_dir>-retry,
    so one malformed reply does not leave an assertion unfinished. RuntimeError from the runner propagates."""
    runs_dir = Path(runs_dir)
    lane_benchmark._run_cases(cases, runs_dir, claude, cwd, timeout, config.BENCHMARK_JUDGE_CLAUDE_ARGS,
                              config.BENCHMARK_JUDGE_MODEL)
    votes = {c["id"]: lane_benchmark._judge_vote(lane_benchmark._case_output(runs_dir, c["id"])) for c in cases}
    redo = [c for c in cases if votes[c["id"]] is None]
    if redo:
        retry_dir = retry_path(runs_dir)
        lane_benchmark._run_cases(redo, retry_dir, claude, cwd, timeout, config.BENCHMARK_JUDGE_CLAUDE_ARGS,
                                  config.BENCHMARK_JUDGE_MODEL)
        for c in redo:
            votes[c["id"]] = lane_benchmark._judge_vote(lane_benchmark._case_output(retry_dir, c["id"]))
    return votes


def retry_path(runs_dir):
    return Path(str(runs_dir) + "-retry")


def keep_usage(*run_dirs):
    """Append the usage lines of the given bench_runner run dirs to the file named by CASE_RUNNER_USAGE_LOG, if set.
    The temp dirs are deleted afterwards, so this is the only record of what a run cost."""
    dest = os.environ.get(USAGE_LOG_ENV)
    if not dest:
        return
    with open(dest, "a") as out:
        for d in run_dirs:
            log = Path(d) / "run.log.jsonl"
            if log.is_file():
                out.write(log.read_text())


class RunnerError(RuntimeError):
    """No verdict can be given for this run."""


class SkillCrash(RunnerError):
    """The skill itself crashed (claude exited non-zero while running it). Output the user would not accept: the test case
    fails. Only run_case turns this into passed false; library callers of evaluate() still see a RunnerError."""

    def __init__(self, crashes):
        self.crashes = dict(crashes)  # {case id: crash text}
        super().__init__("skill crash: " + "; ".join(f"{k}: {v}" for k, v in self.crashes.items()))


def _run_sim(cases, run_dir, claude, cwd, timeout):
    """Run the simulator cases. SkillCrash when every unfinished case ended in a non-zero claude exit; RunnerError for any
    other incompleteness (claude missing, timeout, unreadable output, claude-reported error)."""
    bench_runner = lane_benchmark._scoring_modules()[0]
    crashes = {}

    def isolate(case, rd, bin_, tmo, extra_args):
        out, err = bench_runner.run_case(case, bin_, tmo, extra_args, cwd)
        if err and err.startswith("exit "):
            crashes[case["id"]] = err
        return out, err

    res = bench_runner.run(cases, run_dir, claude=claude, timeout=timeout, cwd=cwd, isolate=isolate,
                           extra_args=["--model", config.BENCHMARK_MODEL, *config.BENCHMARK_CLAUDE_ARGS])
    if res["complete"]:
        return
    unfinished = [c["id"] for c in cases if not bench_runner.case_path(run_dir, c["id"]).exists()]
    if unfinished and all(i in crashes for i in unfinished):
        raise SkillCrash({i: crashes[i] for i in unfinished})
    raise RuntimeError(res["message"])


def skill_md_at(repo, skill, ref):
    """Text of the skill's SKILL.md at ref, read from git objects only. RunnerError when ref or file is missing."""
    last = ""
    for tpl in SKILL_PATHS:
        proc = subprocess.run(["git", "show", f"{ref}:{tpl.format(skill=skill)}"], cwd=repo, capture_output=True, text=True)
        if proc.returncode == 0:
            return proc.stdout
        last = (proc.stderr or proc.stdout).strip()[-ERROR_TAIL:]
    raise RunnerError(f"no SKILL.md for {skill} at {ref}: {last}")


def _scenario_input(scenario):
    return f"{scenario.get('prompt', '')}\n\n{scenario.get('context', '')}".strip()


def evaluate(skill_md, spec, claude, timeout, tmp, scenario_names=None):
    """Run the simulator once per scenario and decide every applicable assertion.
    Returns [{"id", "input", "output", "assertions": [{"assertion", "correction_kind", "result"|"votes"}]}].
    RunnerError when a claude run is incomplete."""
    tmp = Path(tmp)
    scenarios = [s for s in spec.get("scenarios", []) if scenario_names is None or s["name"] in scenario_names]
    sim_cwd, judge_cwd = tmp / "sim-cwd", tmp / "judge-cwd"
    sim_cwd.mkdir(parents=True, exist_ok=True)
    judge_cwd.mkdir(parents=True, exist_ok=True)
    (sim_cwd / "SKILL.md").write_text(skill_md)
    sim = [{"id": f"s{i}", "prompt": assemble_prompts.simulator_prompt(skill_md, spec, sc["name"])} for i, sc in enumerate(scenarios)]
    try:
        _run_sim(sim, tmp / "sim", claude, sim_cwd, timeout)
    except SkillCrash:
        keep_usage(tmp / "sim")
        raise
    except RuntimeError as exc:
        keep_usage(tmp / "sim")
        raise RunnerError(str(exc)) from exc
    outputs = {sc["name"]: lane_benchmark._case_output(tmp / "sim", f"s{i}") for i, sc in enumerate(scenarios)}
    plan, judge = {}, []
    for i, sc in enumerate(scenarios):
        for j, a in enumerate(spec.get("assertions", [])):
            if a.get("scenario") not in (None, sc["name"]):
                continue
            entry = {"correction_kind": a.get("correction_kind"), "assertion": a.get("description")}
            if a.get("check"):
                entry["result"] = eval_checks.run_check(a["check"], outputs[sc["name"]], tmp)["passed"]
            else:
                ids = [f"j{i}-{j}-{n}" for n in range(JUDGE_VOTES)]
                prompt = assemble_prompts.judge_prompt(spec, sc["name"], a["name"], outputs[sc["name"]])
                judge += [{"id": cid, "prompt": prompt} for cid in ids]
                entry["judge_ids"] = ids
            plan.setdefault(sc["name"], []).append(entry)
    try:
        judge_votes = _judge_votes(judge, tmp / "judge", claude, judge_cwd, timeout)
    except RuntimeError as exc:
        keep_usage(tmp / "sim", tmp / "judge", retry_path(tmp / "judge"))
        raise RunnerError(str(exc)) from exc
    keep_usage(tmp / "sim", tmp / "judge", retry_path(tmp / "judge"))
    results = []
    for sc in scenarios:
        assertions = []
        for entry in plan.get(sc["name"], []):
            item = {k: v for k, v in entry.items() if k != "judge_ids"}
            if "judge_ids" in entry:
                item["votes"] = [judge_votes[cid] for cid in entry["judge_ids"]]
            assertions.append(item)
        results.append({"id": sc["name"], "input": _scenario_input(sc), "output": outputs[sc["name"]], "assertions": assertions})
    return results


def case_passed(result):
    """True when every assertion of one evaluate() result passes. RunnerError when any is unfinished."""
    outcomes = [eval_score.assertion_outcome(a) for a in result["assertions"]]
    if not outcomes or any(o is None for o in outcomes):
        raise RunnerError("unfinished assertion (no result, or a judge vote could not be read)")
    return all(outcomes)


def _record_crash(run_dir, case_id, ref, crash):
    """Run record of a crashed case at <run_dir>/cases/<case id>.run.json, same shape as worktree_run's."""
    record = {"id": case_id, "branch": None, "ref": ref, "commands": [], "files_written": [], "denied": [],
              "service_calls": [], "error": crash}
    worktree_run.write_record(run_dir, case_id, record)


def _keep_gate_run(run_dir, name, ref, repo, result, passed):
    """Write one gate run (output, each assertion's result or judge votes, the verdict) to
    <run_dir>/gate/<scenario name>@<short sha of ref>.json, so a rejected or redrafted case can be read afterwards."""
    proc = subprocess.run(["git", "rev-parse", "--short=12", ref], cwd=repo, capture_output=True, text=True)
    sha = proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else re.sub(r"[^\w.-]", "_", ref)
    out = Path(run_dir) / "gate"
    out.mkdir(parents=True, exist_ok=True)
    record = dict(result, ref=ref, sha=sha, passed=passed)
    (out / f"{name}@{sha}.json").write_text(json.dumps(record, indent=1))


def run_case(skill, case, ref, repo, claude, timeout, work_dir=None, run_dir=None):
    """Whether the case passes on the skill as of ref. A skill crash is a failing case (False) and, with run_dir, its text
    is recorded in the run record; a harness failure raises RunnerError."""
    skill_md = skill_md_at(repo, skill, ref)
    spec = {"scenarios": [case["scenario"]], "assertions": case["assertions"]}
    tmp = tempfile.mkdtemp(prefix=config.RUN_DIR_PREFIX + "case-", dir=work_dir)
    try:
        result = evaluate(skill_md, spec, claude, timeout, tmp)[0]
        passed = case_passed(result)
        if run_dir:
            _keep_gate_run(run_dir, case["scenario"]["name"], ref, repo, result, passed)
        return passed
    except SkillCrash as exc:
        if run_dir:
            cid = case["scenario"]["name"]
            _record_crash(run_dir, cid, ref, exc.crashes.get("s0", str(exc)))
        return False
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_skill_in_worktree(case_id, prompt, ref, repo, claude, timeout, run_dir, extra_args=(), fixtures_dir=None,
                          work_dir=None):
    """The whole skill workflow for one prompt, run in a throwaway worktree at ref (ADR-0010). Returns claude's JSON
    output; the run record lands at <run_dir>/cases/<case_id>.run.json. RunnerError when the run did not finish.
    The worktree is gone afterwards, also after a crash or timeout."""
    out, err = worktree_run.run_isolated({"id": case_id, "prompt": prompt}, run_dir, claude, timeout,
                                         list(extra_args), repo, ref, fixtures_dir, work_dir)
    if err:
        raise RunnerError(err)
    return out


def judge_callable(claude, timeout, work_dir=None):
    """(input, output, assertion text) -> bool: 3 isolated judge runs, 2 of 3 pass. An unreadable vote is run once more;
    RunnerError when it is still unreadable."""
    def judge(input_text, output_text, assertion):
        spec = {"scenarios": [{"name": "c", "prompt": input_text, "context": ""}],
                "assertions": [{"name": "a", "description": assertion}]}
        prompt = assemble_prompts.judge_prompt(spec, "c", "a", output_text)
        tmp = Path(tempfile.mkdtemp(prefix=config.RUN_DIR_PREFIX + "judge-", dir=work_dir))
        try:
            cases = [{"id": f"v{n}", "prompt": prompt} for n in range(JUDGE_VOTES)]
            (tmp / "cwd").mkdir()
            by_id = _judge_votes(cases, tmp / "runs", claude, tmp / "cwd", timeout)
            votes = [by_id[c["id"]] for c in cases]
        except RuntimeError as exc:
            raise RunnerError(str(exc)) from exc
        finally:
            keep_usage(tmp / "runs", retry_path(tmp / "runs"))
            shutil.rmtree(tmp, ignore_errors=True)
        out = eval_score.assertion_outcome({"votes": votes})
        if out is None:
            raise RunnerError("judge vote could not be read")
        return out
    return judge


def run_doc(skill, doc, repo, claude, timeout, names=(), work_dir=None):
    """The skill as it is now (HEAD) over every scenario of an eval document; sanitized results for the spot-check.
    {"cases": [{"id", "input", "output", "assertions"}]}. Input and output are scrubbed (they get committed)."""
    skill_md = skill_md_at(repo, skill, "HEAD")
    tmp = tempfile.mkdtemp(prefix=config.RUN_DIR_PREFIX + "doc-", dir=work_dir)
    try:
        cases = evaluate(skill_md, doc, claude, timeout, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for c in cases:
        c["input"] = test_case_builder.scrub(c["input"], names)
        c["output"] = test_case_builder.scrub(c["output"], names)
    return {"cases": cases}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run one test case against a skill at a git ref; print {passed}.")
    ap.add_argument("--skill", required=True)
    ap.add_argument("--repo", default=str(SHARED_ROOT.parent), help="git checkout holding the history (default: this one)")
    ap.add_argument("--claude", default=os.environ.get("CLAUDE_BIN", "claude"))
    ap.add_argument("--timeout", type=float, default=config.BENCHMARK_TIMEOUT_SECONDS)
    ap.add_argument("--work-dir", default=None, help="parent of the temp dirs (default: system temp)")
    ap.add_argument("--run-dir", default=None, help="where crash records (<run-dir>/cases/<id>.run.json) and finished gate runs (<run-dir>/gate/) are kept")
    args = ap.parse_args(argv)
    try:
        req = json.loads(sys.stdin.read())
        passed = run_case(args.skill, req["case"], req["ref"], args.repo, args.claude, args.timeout, args.work_dir,
                          args.run_dir)
    except (RunnerError, KeyError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps({"passed": passed}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
