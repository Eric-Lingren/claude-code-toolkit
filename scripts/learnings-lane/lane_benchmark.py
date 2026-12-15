#!/usr/bin/env python3
"""lane_benchmark.py: score a skill before and after a lane PR merges; flag a drop with a revert path.

What: run(listing, applied_ids, run_benchmark, ...) takes the write-back's PR listing and the learning ids that
  write-back applied this pass. For each lane PR merged this pass whose target is a skill, it calls
  run_benchmark(skill, rev, timeout=) twice: at "<merge_sha>^" (before) and at "<merge_sha>" (after). Each returns a score
  (0-100) or None (the skill has no benchmark definition). The result is stored per PR number in a local state file
  (config.BENCHMARK_FILE in the lane state dir, never committed) and returned as records.
  A drop is an after score at least config.BENCHMARK_DROP_POINTS below the before score; smaller dips are judge noise.
  A dropped record carries a revert path: the command a human runs. It is only ever a string. Nothing here runs it,
  and nothing here merges: the command opens a draft PR (change-revert.sh when a change record exists for the merge
  commit, else lane-revert-pr.sh: git revert on a new branch plus gh pr create --draft).
  A pass scores at most config.MAX_BENCHMARKS_PER_PASS PRs and starts no PR after config.BENCHMARK_PASS_BUDGET_SECONDS
  of benchmarking. The rest are stored as "deferred" (no attempt used) and returned in "deferred"; a later pass
  scores them. This bounds how long the kick lock is held.
  A PR is scored once. A run that raised is stored as an error record and retried on a later pass, at most
  MAX_ATTEMPTS runs in all, so a broken benchmark cannot burn cost every tick.
  render(records) -> digest lines: nothing when empty, a count line, one line per scored target, and a
  "SCORE DROP" line plus the revert command for each drop. No drop means no revert line.
Default runner (default_runner): a headless `claude -p` of /improve-skill-benchmarks in a throwaway worktree cut at
  the rev, measure-only (one iteration, no file writes), reading the skill's existing eval definition. A skill with
  no eval definition is not scored (None) and no model is called. The score is computed by script (bench_runner.py runs the
  test cases, eval_checks.py and 3 judge votes decide each assertion, eval_score.py counts), never written by a model.
Who: run() is called only by the `score` command below, with a one-PR listing and default_runner as the runner.
Manual command: `lane_benchmark.py score <PR number>` scores one merged learning PR on demand (the post-merge digest and
  the session-start reminder point at it); neither the lane nor a hook ever calls it.
  It bypasses the MAX_ATTEMPTS cap (ignore_cap) and restarts a capped error record's attempt count, so it can always retry.
Post-apply benchmark: `lane_benchmark.py commit <skill> <sha>` scores "<sha>^" and "<sha>" for one /improve-skill-learnings
  apply, both against the eval.json as committed at <sha> (the post-apply one), and stores the record under the commit sha
  in the benchmarks.json "commits" section. It first calibrates the skill's noise floor (calibrate: repeated scores of
  "<sha>^", skipped while the stored one is fresh). A drop of at least the skill's stored noise-floor threshold (else
  config.BENCHMARK_DROP_POINTS) is recorded as dropped. interactive_run.apply starts it in the background, with no prompt,
  only for a scorable skill; the model runs in that user-started process. No hook ever runs it.
Tests: tests/test_lane_benchmark.py stubs the runner; nothing in them runs a model or the real benchmark.
"""
import contextlib
import fcntl
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHARED_ROOT = HERE.parent.parent  # claude-code-shared/
REPO = SHARED_ROOT.parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("lane_benchmark_config", HERE / "config.py")
lane_writeback = load_module("lane_benchmark_writeback", HERE / "lane_writeback.py")
procgroup = load_module("lane_benchmark_procgroup", HERE / "procgroup.py")
change_records_path = load_module(
    "lane_benchmark_change_records_path", SHARED_ROOT / "scripts" / "shared" / "change_records_path.py"
).change_records_path

MAX_ATTEMPTS = config.BENCHMARK_MAX_ATTEMPTS
# Tail of git/claude stderr kept in a RuntimeError message.
ERROR_TAIL_CHARS = 200
CHANGE_REVERT = "claude-code-shared/scripts/attribution/change-revert.sh"
LANE_REVERT = "claude-code-shared/scripts/learnings-lane/lane-revert-pr.sh"
JUDGE_VOTES = 3
FENCE_RE = re.compile(r"\A```(?:json)?\s*(.*?)\s*```\Z", re.DOTALL | re.IGNORECASE)
SKILL_DIR = SHARED_ROOT / "skills" / "improve-skill-benchmarks" / "scripts"


def _scoring_modules():
    """The scripted runner and scoring modules, loaded on first use (a default run only; the digest paths never need them)."""
    return (load_module("lane_benchmark_bench_runner", HERE / "bench_runner.py"),
            load_module("lane_benchmark_eval_score", HERE / "eval_score.py"),
            load_module("lane_benchmark_assemble_prompts", SKILL_DIR / "assemble_prompts.py"),
            load_module("lane_benchmark_eval_checks", SKILL_DIR / "eval_checks.py"))


def strip_claude_config(wt):
    """Remove checkout-supplied Claude config (.claude/, .mcp.json) so PR hooks/settings never load in the run."""
    for name in (".claude", ".mcp.json"):
        path = Path(wt) / name
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        if os.path.lexists(path):
            raise RuntimeError(f"could not remove checkout-supplied {name} from {wt}")


# --- state ---------------------------------------------------------------------------------------------------------

def default_state_path():
    return Path(config.state_dir()) / config.BENCHMARK_FILE


def _load(path):
    data = config.read_json(path)
    prs = data.get("prs") if isinstance(data, dict) else None
    return prs if isinstance(prs, dict) else {}


def load_records(path=None):
    """The stored per-PR benchmark records {pr number (str): record}; {} when the file is missing or unreadable.

    Public reader for digest code (lane_status's metrics line): records carry status scored, unscored, error or
    deferred, plus target, before, after, delta and dropped on scored ones."""
    return _load(Path(path or default_state_path()))


@contextlib.contextmanager
def _locked(path):
    """Exclusive advisory lock (flock on <path>.lock) around a read-modify-write of the state file.

    Detached commit benchmarks and the manual score path can overlap; write_private_atomic stops a torn file but
    not a lost update. Not reentrant: never nest."""
    path = Path(path)
    config.ensure_private_dir(path.parent)
    fd = os.open(str(path) + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _save(path, prs, changed=None):
    """Write prs. With changed ({pr: record}), re-read the stored prs under the lock and overlay only those."""
    with _locked(path):
        if changed is not None:
            prs = dict(_load(path), **changed)
        _write(path, prs)


def _write(path, prs):
    keep = sorted(prs, key=lambda key: int(key) if str(key).isdigit() else -1)[-config.BENCHMARK_RECORDS_CAP:]
    doc = {"prs": {key: prs[key] for key in keep}}
    thresholds = load_thresholds(path)
    if thresholds:
        doc["thresholds"] = thresholds
    commits = load_commit_records(path)
    if commits:
        doc["commits"] = commits
    config.write_private_atomic(path, json.dumps(doc, indent=2, sort_keys=True) + "\n")


# --- per-skill noise floor -----------------------------------------------------------------------------------------

def load_thresholds(path=None):
    """Stored per-skill drop thresholds {skill: {"threshold", "scores", "scenario_count"}}; {} when none."""
    data = config.read_json(Path(path or default_state_path()))
    found = data.get("thresholds") if isinstance(data, dict) else None
    return found if isinstance(found, dict) else {}


def noise_threshold(scores):
    """Drop threshold for observed scores: the larger of BENCHMARK_DROP_POINTS or twice the spread (max - min)."""
    return max(config.BENCHMARK_DROP_POINTS, 2 * (max(scores) - min(scores)))


def needs_calibration(stored, scenario_count):
    """True with no stored calibration, or when the scenario count grew by CALIBRATION_GROWTH or more since it."""
    if not isinstance(stored, dict) or not _is_score(stored.get("scenario_count")):
        return True
    return scenario_count - stored["scenario_count"] >= config.CALIBRATION_GROWTH


def scenario_count(skill, eval_file=None):
    """Scenarios in the skill's eval.json (or in eval_file when given); 0 when missing or unreadable."""
    data = config.read_json(eval_file or eval_path(skill))
    scenarios = data.get("scenarios") if isinstance(data, dict) else None
    return len(scenarios) if isinstance(scenarios, list) else 0


def calibrate(skill, run_benchmark, rev, count, state_path=None, runs=None, timeout=None):
    """Score rev `runs` times (default config.CALIBRATION_RUNS) and store the skill's drop threshold in the state file.

    Skips (returns the stored record) when calibrated and the scenario count grew by less than CALIBRATION_GROWTH.
    Returns None, storing nothing, when any run gives no score. run_benchmark is injected; tests use a fake."""
    state_path = Path(state_path or default_state_path())
    stored = load_thresholds(state_path).get(skill)
    if not needs_calibration(stored, count):
        return stored
    scores = [run_benchmark(skill, rev, timeout=timeout) for _ in range(runs or config.CALIBRATION_RUNS)]
    if not all(_is_score(score) for score in scores):
        return None
    record = {"threshold": _num(noise_threshold(scores)), "scores": [_num(score) for score in scores],
              "scenario_count": count}
    with _locked(state_path):
        doc = config.read_json(state_path)
        doc = doc if isinstance(doc, dict) else {}
        doc["thresholds"] = dict(load_thresholds(state_path), **{skill: record})
        doc.setdefault("prs", {})
        config.write_private_atomic(state_path, json.dumps(doc, indent=2, sort_keys=True) + "\n")
    return record


# --- post-apply commit records -------------------------------------------------------------------------------------

def load_commit_records(path=None):
    """Stored post-apply records {commit sha: record}; {} when none. Public reader for digest code."""
    data = config.read_json(Path(path or default_state_path()))
    found = data.get("commits") if isinstance(data, dict) else None
    return found if isinstance(found, dict) else {}


def drop_threshold(skill, state_path=None):
    """The skill's stored noise-floor threshold, else config.BENCHMARK_DROP_POINTS."""
    stored = load_thresholds(state_path).get(skill)
    value = stored.get("threshold") if isinstance(stored, dict) else None
    return value if _is_score(value) else config.BENCHMARK_DROP_POINTS


def _store_commit(path, sha, record):
    """Write one commit record, keeping every other section (prs, thresholds, other commits) as it is."""
    with _locked(path):
        doc = config.read_json(path)
        doc = doc if isinstance(doc, dict) else {}
        doc["commits"] = dict(load_commit_records(path), **{sha: record})
        doc.setdefault("prs", {})
        config.write_private_atomic(path, json.dumps(doc, indent=2, sort_keys=True) + "\n")


def committed_eval(repo, sha, skill):
    """Text of the skill's eval.json as committed at sha (the post-apply file). RuntimeError when git has none."""
    rel = "/".join(("claude-code-shared", *config.EVAL_RUNS_SUBPATH, skill, "eval.json"))
    proc = subprocess.run(["git", "show", f"{sha}:{rel}"], cwd=repo, capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(f"git show {sha}:{rel}: {(proc.stderr or proc.stdout).strip()[-ERROR_TAIL_CHARS:]}")
    return proc.stdout


def _as_score(result):
    """A run's score: a number passes through; a scripted_results dict is scored over its finished cases
    (partial_score). Raises when a dict run stopped at the usage limit with too few cases, so no later run starts."""
    if not isinstance(result, dict):
        return result
    score = partial_score(result)
    if score is None and result.get("usage_limit"):
        raise RuntimeError("stopped at the usage limit")
    return score


def score_commit(skill, sha, repo, runner_factory=None, state_path=None, read_committed=None, timeout=None, base=None):
    """Score one apply (a commit, or a session's run of commits) before and after, with the same post-apply eval.json for
    both, and store the record under sha.

    base: the "before" rev (default "<sha>^"). A session of several applies passes the parent of its first commit, so the
    whole session is scored once instead of once per commit.
    runner_factory(repo, eval_file) -> run_benchmark(skill, rev, timeout=): called once with the path of a temp copy of
    the eval.json as committed at sha, so base and sha are both scored against that one file. Default: default_runner in
    partial mode: a run returns per-case results, and before and after are compared on the cases that finished in both
    (partial_compare), so a few unfinished cases no longer void the whole score. A runner returning plain scores is used as is.
    Before scoring, calibrate() measures the skill's noise floor (config.CALIBRATION_RUNS extra runs at base) when none
    is stored or the scenario count grew by config.CALIBRATION_GROWTH or more; drop_threshold(skill) is read after that.
    A drop of at least drop_threshold(skill) sets dropped. A run that raised is stored as an error record and returned;
    this never raises for a runner failure. Returns the stored record."""
    state_path = Path(state_path or default_state_path())
    runner_factory = runner_factory or (lambda repo_dir, eval_file: default_runner(
        repo_dir, eval_file=eval_file, score_set=True, partial=True))
    before_rev = base or sha + "^"
    base_record = {"commit": sha, "target": skill}
    if base:
        base_record["base"] = base
    threshold = drop_threshold(skill, state_path)
    tmp = Path(tempfile.mkdtemp(prefix=config.RUN_DIR_PREFIX + "eval-"))
    coverage = {}
    try:
        eval_file = tmp / "eval.json"
        eval_file.write_text((read_committed or committed_eval)(repo, sha, skill))
        run_benchmark = runner_factory(repo, eval_file)

        def scored_run(skill_name, rev, timeout=None):
            return _as_score(run_benchmark(skill_name, rev, timeout=timeout))

        # Calibrate the noise floor first (a no-op while the stored one is fresh), so the threshold below is the
        # skill's own. A calibration that gave no score stores nothing and the default drop points apply.
        calibrate(skill, scored_run, before_rev, scenario_count(skill, eval_file), state_path=state_path,
                  timeout=timeout)
        threshold = drop_threshold(skill, state_path)
        base_record["threshold"] = _num(threshold)
        before = run_benchmark(skill, before_rev, timeout=timeout)
        if isinstance(before, dict) and before.get("usage_limit") and partial_score(before) is None:
            raise RuntimeError("stopped at the usage limit")
        after = run_benchmark(skill, sha, timeout=timeout)
        if isinstance(before, dict) and isinstance(after, dict):
            paired = partial_compare(before, after)
            before, after = paired["before"], paired["after"]
            coverage = {"cases_scored": paired["cases_scored"], "cases_total": paired["cases_total"]}
        else:
            before, after = _as_score(before), _as_score(after)
    except Exception as error:  # noqa: BLE001 - a failed benchmark must never raise into the caller
        record = dict(base_record, status="error", error=config.safe_error(error))
        record.setdefault("threshold", _num(threshold))
    else:
        record = dict(base_record, status="scored", before=None, after=None, delta=None, dropped=False, **coverage)
        if _is_score(before) and _is_score(after):
            record.update(before=_num(before), after=_num(after), delta=_num(after - before),
                          dropped=is_drop(before, after, threshold))
        else:
            record["status"] = "unscored"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    record["scored_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        _store_commit(state_path, sha, record)
    except OSError as error:
        record["error"] = f"benchmark state not saved: {error}"
    return record


# --- revert path ---------------------------------------------------------------------------------------------------

def revert_path(pr_number, target, merge_sha, url, change_id, parents):
    """The command a human runs to revert the merged change. A string only: never run here, never merges."""
    if change_id:
        return {"kind": "change-revert", "command": shlex.join([CHANGE_REVERT, str(change_id)])}
    cmd = [LANE_REVERT, str(pr_number), str(target), str(merge_sha)]
    if url:
        cmd += ["--url", url]
    if parents > 1:
        cmd.append("--mainline")
    return {"kind": "git-revert", "command": shlex.join(cmd)}


# --- run -----------------------------------------------------------------------------------------------------------

def _num(value):
    return round(value, 2) if isinstance(value, float) else value


def is_drop(before, after, threshold):
    """True when after is at least threshold points below before (the boundary is inclusive)."""
    return before - after >= threshold


def _is_score(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def candidates(listing, applied_ids, skill_exists, known, ignore_cap=False):
    """Merged lane PRs to score: just applied by this pass's write-back, or an earlier failed run still under the cap.

    ignore_cap (the manual command): an error record at the cap is a candidate again, with its attempts reset to 0."""
    applied = set(applied_ids or [])
    out = []
    for pr in listing or []:
        head = pr.get("head_branch") or ""
        if (pr.get("state") or "").upper() != "MERGED" or not pr.get("merge_sha") or not pr.get("number"):
            continue
        if not head.startswith(config.LANE_BRANCH_PREFIX):
            continue
        target = config.lane_target(head)
        if not skill_exists(target) or config.retired(target, SHARED_ROOT):
            continue
        prior = known.get(str(pr["number"]))
        if prior and prior.get("status") not in ("error", "deferred"):
            continue
        capped = bool(prior) and prior.get("attempts", 0) >= MAX_ATTEMPTS
        if capped and not ignore_cap:
            continue
        fresh = bool(applied & set(lane_writeback.trailer_ids(pr.get("commit_messages") or [])))
        if fresh or prior:
            out.append({"number": pr["number"], "url": pr.get("url"), "target": target, "merge_sha": pr["merge_sha"],
                        "attempts": 0 if capped else (prior or {}).get("attempts", 0)})
    return out


MIN_RUN_SECONDS = 60  # floor so a nearly spent budget still gives a run a usable timeout


def _run_timeout(clock, started, budget_seconds):
    """Per-run timeout: the smaller of the full run timeout and the budget left, so the pass ends near its budget."""
    remaining = budget_seconds - (clock() - started)
    return max(MIN_RUN_SECONDS, min(config.BENCHMARK_TIMEOUT_SECONDS, remaining))


def run(listing, applied_ids, run_benchmark, state_path=None, skill_exists=None, find_change_id=None,
        merge_parents=None, repo=None, max_per_pass=None, budget_seconds=None, clock=time.monotonic,
        ignore_cap=False):
    """Score each newly merged skill target before and after, within the per-pass cap and time budget.
    Returns {"records": [...], "errors": [...], "deferred": [pr numbers not started this pass]}.

    Never raises for a runner failure: that PR gets an error record (retried later) and a line in "errors".
    ignore_cap lets a PR whose error record reached MAX_ATTEMPTS run again (the manual command sets it)."""
    state_path = Path(state_path or default_state_path())
    skill_exists = skill_exists or default_skill_exists(repo)
    find_change_id = find_change_id or default_find_change_id(repo)
    merge_parents = merge_parents or default_merge_parents(repo)
    known = _load(state_path)
    snapshot = dict(known)
    max_per_pass = config.MAX_BENCHMARKS_PER_PASS if max_per_pass is None else max_per_pass
    budget_seconds = config.BENCHMARK_PASS_BUDGET_SECONDS if budget_seconds is None else budget_seconds
    result = {"records": [], "errors": [], "deferred": []}
    started, tried = clock(), 0
    for candidate in candidates(listing, applied_ids, skill_exists, known, ignore_cap):
        sha, target, number = candidate["merge_sha"], candidate["target"], candidate["number"]
        base = {"pr": number, "url": candidate["url"], "target": target, "merge_sha": sha}
        if tried >= max_per_pass or clock() - started >= budget_seconds:
            known[str(number)] = dict(base, status="deferred", attempts=candidate["attempts"])
            result["deferred"].append(number)
            continue
        tried += 1
        try:
            before = run_benchmark(target, sha + "^", timeout=_run_timeout(clock, started, budget_seconds))
            after = run_benchmark(target, sha, timeout=_run_timeout(clock, started, budget_seconds))
        except Exception as error:  # noqa: BLE001 - one target's benchmark must not stop the rest
            msg = config.safe_error(error)
            known[str(number)] = dict(base, status="error", attempts=candidate["attempts"] + 1, error=msg)
            result["errors"].append(f"benchmark {target} PR #{number}: {msg}")
            continue
        rec = dict(base, status="scored", before=None, after=None, delta=None, dropped=False, revert=None)
        if _is_score(before) and _is_score(after):
            rec.update(before=_num(before), after=_num(after), delta=_num(after - before))
            if is_drop(before, after, config.BENCHMARK_DROP_POINTS):
                rec["dropped"] = True
                rec["revert"] = revert_path(number, target, sha, candidate["url"], find_change_id(sha), merge_parents(sha))
        else:
            rec["status"] = "unscored"
        known[str(number)] = rec
        result["records"].append(rec)
    if result["records"] or result["errors"] or result["deferred"]:
        try:
            _save(state_path, known, changed={k: v for k, v in known.items() if snapshot.get(k) != v})
        except OSError as error:
            result["errors"].append(f"benchmark state not saved: {error}")
    return result


# --- digest --------------------------------------------------------------------------------------------------------

def _fmt(value):
    return f"{value:g}" if isinstance(value, float) else str(value)


def render_deferred(deferred):
    """One digest line when PRs were left for a later pass. None deferred: no lines."""
    if not deferred:
        return []
    return [f"benchmarks: {len(deferred)} merged target(s) deferred to a later pass "
            f"(PR {', '.join('#' + str(pr_number) for pr_number in deferred)}; per-pass cap or time budget reached)"]


def render(records):
    """Digest lines for records scored this pass. No records: no lines."""
    if not records:
        return []
    scored = [record for record in records if record["status"] == "scored"]
    drops = [record for record in scored if record["dropped"]]
    head = f"benchmarks: {len(scored)} merged target(s) scored"
    lines = [head + (f", {len(drops)} score drop(s)" if drops else "")]
    for record in records:
        if record["status"] != "scored":
            lines.append(f"  {record['target']} (#{record['pr']}): not scored (no benchmark definition or no score)")
            continue
        delta = record["delta"]
        lines.append(f"  {record['target']} (#{record['pr']}): {_fmt(record['before'])} -> {_fmt(record['after'])} "
                     f"({'+' if delta > 0 else ''}{_fmt(delta)})")
    for record in drops:
        lines.append(f"SCORE DROP: {record['target']} {_fmt(record['before'])} -> {_fmt(record['after'])} after PR #{record['pr']}"
                     + (f" ({record['url']})" if record.get("url") else ""))
        lines.append(f"  revert (opens a draft PR, never merges; run it yourself): {record['revert']['command']}")
    return lines


# --- default (real) effects ----------------------------------------------------------------------------------------

def default_skill_exists(repo):
    root = Path(repo or REPO)
    return lambda target: (root / "claude-code-shared" / "skills" / target / "SKILL.md").is_file()


def default_find_change_id(repo):
    """Change id whose record names this merge commit, or None. Records: <repo>/attribution/change-records."""
    folder = Path(repo) / change_records_path().relative_to(SHARED_ROOT.parent) if repo else change_records_path()

    def find(sha):
        for path in sorted(folder.glob("chg-*.json")):
            try:
                rec = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if isinstance(rec, dict) and rec.get("merged_sha") == sha and rec.get("change_id"):
                return rec["change_id"]
        return None
    return find


def default_merge_parents(repo):
    def parents(sha):
        result = subprocess.run(["git", "rev-list", "--parents", "-n", "1", sha], cwd=repo or ".", capture_output=True,
                           text=True)
        return max(len(result.stdout.split()) - 1, 1) if result.returncode == 0 else 1
    return parents


def eval_path(skill):
    return SHARED_ROOT / "skills" / "improve-skill-benchmarks" / "runs" / skill / "eval.json"


def _case_output(run_dir, cid):
    bench_runner = _scoring_modules()[0]
    return str(json.loads(bench_runner.case_path(run_dir, cid).read_text())["output"].get("result") or "")


def _case_output_or_none(run_dir, cid):
    """The saved output of one case, or None when the case never finished (no saved file)."""
    bench_runner = _scoring_modules()[0]
    return _case_output(run_dir, cid) if bench_runner.case_path(run_dir, cid).exists() else None


def _run_cases(cases, run_dir, claude, cwd, timeout, tool_args=None, model=None):
    """Run cases through bench_runner (tool args, benchmark model, given cwd) and return its result dict. Never raises
    for unfinished cases: the caller reads which cases saved an output.
    tool_args defaults to config.BENCHMARK_CLAUDE_ARGS; model defaults to config.BENCHMARK_MODEL (judge runs pass BENCHMARK_JUDGE_MODEL)."""
    tool_args = config.BENCHMARK_CLAUDE_ARGS if tool_args is None else tool_args
    model = model or config.BENCHMARK_MODEL
    if not cases:
        return {"complete": True}
    return _scoring_modules()[0].run(cases, run_dir, claude=claude, timeout=timeout, cwd=cwd,
                                     extra_args=["--model", model, *tool_args])


def _judge_vote(text):
    """True/False from one strict JSON object with a boolean "pass" (optionally in one code fence); None otherwise.
    None means the vote is unfinished, never a failing vote."""
    body = (text or "").strip()
    fenced = FENCE_RE.match(body)
    if fenced:
        body = fenced.group(1)
    try:
        obj = json.loads(body)
    except ValueError:
        return None
    if isinstance(obj, dict) and isinstance(obj.get("pass"), bool):
        return obj["pass"]
    return None


SCORE_SET_TUNING = 3  # per correction kind: tuning cases in the score set
SCORE_SET_HELD_OUT = 2  # per correction kind: held-out cases in the score set


def confirmed_source_ids(path=None):
    """Ids of learnings whose confidence is "confirmed" in unified-learnings.jsonl (LOG_LEARNING_DEST's dir if set)."""
    if path is None:
        dest = os.environ.get("LOG_LEARNING_DEST")
        path = Path(dest) / "unified-learnings.jsonl" if dest else config.UNIFIED
    ids = set()
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return ids
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("confidence") == "confirmed" and row.get("id"):
            ids.add(row["id"])
    return ids


def select_score_set(scenarios, confirmed=None):
    """The capped score set of a skill's live scenarios: per correction kind up to SCORE_SET_TUNING tuning and
    SCORE_SET_HELD_OUT held-out cases. Within a side, cases whose source_id is a confirmed learning come first, then the
    newest first (later in the file = added later). A case beyond the cap is left out, however new; the cap is applied on
    every learning apply, the backfill is the only path that grows a side past it. A scenario with no correction_kind
    (an old-format case) is kept uncapped. Returns the kept scenarios in file order."""
    confirmed = set(confirmed or ())
    live = [(i, sc) for i, sc in enumerate(scenarios) if not sc.get("retired")]
    keep = {i for i, sc in live if not sc.get("correction_kind")}
    for kind in {sc["correction_kind"] for _, sc in live if sc.get("correction_kind")}:
        for held, cap in ((False, SCORE_SET_TUNING), (True, SCORE_SET_HELD_OUT)):
            side = [(i, sc) for i, sc in live if sc.get("correction_kind") == kind
                    and (sc.get("held_out") is True) == held]
            side.sort(key=lambda item: (item[1].get("source_id") not in confirmed, -item[0]))
            keep.update(i for i, _ in side[:cap])
    return [sc for i, sc in live if i in keep]


def applicable_kinds(skill, cases, rows=None):
    """Correction kinds that count toward the score (CONTEXT.md, ADR-0008): kinds_applying for the skill (3+ corrections),
    not every kind the assertions carry. A benchmark whose assertions are all untagged (kind None) has no kinds to
    filter, so None stays applicable; once any assertion carries a kind, None drops out like a below-bar kind.
    rows: unified-learnings rows (default: the learnings file)."""
    kinds = {a.get("correction_kind") for c in cases for a in c["assertions"]}
    if kinds <= {None}:
        return kinds
    elig = load_module("lane_benchmark_eligibility", HERE / "eval_eligibility.py")
    if rows is None:
        rows = elig.load_rows(config.UNIFIED)
    counts = {}
    for row in rows:
        if row.get("improves") == skill and elig.is_skill_correction(row) and elig.is_usable(row):
            kind, _ = elig.classify(row)
            counts[kind] = counts.get(kind, 0) + 1
    return set(elig.kinds_applying(counts, skill)) & kinds


def scripted_score(skill, wt, definition, tmp, claude, timeout=None, score_set=False):
    """Score the skill checked out at wt against the benchmark definition, 0-100. No model writes or counts a score.

    Per live test case: a simulator run of SKILL.md (bench_runner), then each applicable assertion is decided by its
    scripted check (eval_checks) or by 3 judge runs, 2 of 3 passing (bench_runner); eval_score counts the cases.
    Raises RuntimeError when a run is incomplete or no case has an applicable assertion."""
    res = scripted_results(skill, wt, definition, tmp, claude, timeout=timeout, score_set=score_set)
    out = _scoring_modules()[1].score({"cases": res["cases"]}, res["applicable"])
    if not out["complete"]:
        raise RuntimeError(out["message"] + (" (stopped at the usage limit)" if res["usage_limit"] else ""))
    if out["score"] is None:
        raise RuntimeError("benchmark has no scorable test case")
    return round(out["score"] * 100, 2)


def scripted_results(skill, wt, definition, tmp, claude, timeout=None, score_set=False):
    """The per-case results of one benchmark run, finished or not: {"cases", "applicable", "usage_limit"}.

    Same runs as scripted_score, but an unfinished case (simulator or a judge vote that never finished) stays in "cases"
    as unfinished instead of failing the whole run, so a caller can score the cases that did finish (partial_compare).
    Once a run hits the usage limit no later stage starts. Never raises for unfinished cases."""
    _, eval_score, assemble_prompts, eval_checks = _scoring_modules()
    spec = json.loads(Path(definition).read_text())
    skill_md = (Path(wt) / "claude-code-shared" / "skills" / skill / "SKILL.md").read_text()
    scenarios = [sc for sc in spec.get("scenarios", []) if not sc.get("retired")]
    if score_set:
        scenarios = select_score_set(scenarios, confirmed_source_ids())
    sim = [{"id": f"s{i}", "prompt": assemble_prompts.simulator_prompt(skill_md, spec, sc["name"])}
           for i, sc in enumerate(scenarios)]
    sim_dir, judge_dir = Path(tmp) / "sim", Path(tmp) / "judge"
    # Isolation is enforced by cwd and tools, not only by prompt assembly (ADR-0009). The simulator runs in a copy
    # holding SKILL.md alone (no eval.json, learnings.md or the rest of the checkout); judges run in an empty dir with
    # no tools.
    sim_cwd, judge_cwd = Path(tmp) / "sim-cwd", Path(tmp) / "judge-cwd"
    sim_cwd.mkdir(parents=True, exist_ok=True)
    judge_cwd.mkdir(parents=True, exist_ok=True)
    (sim_cwd / "SKILL.md").write_text(skill_md)
    sim_res = _run_cases(sim, sim_dir, claude, sim_cwd, timeout)
    usage_limit = bool(sim_res.get("usage_limit"))
    outputs = {sc["name"]: _case_output_or_none(sim_dir, f"s{i}") for i, sc in enumerate(scenarios)}
    plan, judge = {}, []
    for i, sc in enumerate(scenarios):
        for j, a in enumerate(spec.get("assertions", [])):
            if a.get("scenario") not in (None, sc["name"]):
                continue
            entry = {"correction_kind": a.get("correction_kind")}
            if outputs[sc["name"]] is None:
                entry["unfinished"] = True  # no simulator output: nothing to check or judge
            elif a.get("check"):
                entry["result"] = eval_checks.run_check(a["check"], outputs[sc["name"]],
                                                        Path(definition).parent)["passed"]
            else:
                ids = [f"j{i}-{j}-{n}" for n in range(JUDGE_VOTES)]
                prompt = assemble_prompts.judge_prompt(spec, sc["name"], a["name"], outputs[sc["name"]])
                judge += [{"id": cid, "prompt": prompt} for cid in ids]
                entry["judge_ids"] = ids
            plan.setdefault(sc["name"], []).append(entry)
    if not usage_limit:
        judge_res = _run_cases(judge, judge_dir, claude, judge_cwd, timeout, config.BENCHMARK_JUDGE_CLAUDE_ARGS,
                               config.BENCHMARK_JUDGE_MODEL)
        usage_limit = bool(judge_res.get("usage_limit"))
    cases = []
    for sc in scenarios:
        assertions = []
        for entry in plan.get(sc["name"], []):
            item = {"correction_kind": entry["correction_kind"]}
            if "result" in entry:
                item["result"] = entry["result"]
            elif "judge_ids" in entry:
                item["votes"] = [_judge_vote(_case_output_or_none(judge_dir, cid)) for cid in entry["judge_ids"]]
            assertions.append(item)  # an item with neither a result nor votes is unfinished (eval_score)
        cases.append({"id": sc["name"], "assertions": assertions})
    return {"cases": cases, "applicable": applicable_kinds(skill, cases), "usage_limit": usage_limit}


def _finished_ids(results):
    """Ids of the cases in one scripted_results run that finished (scored or skipped, not unfinished)."""
    eval_score = _scoring_modules()[1]
    return {c["id"] for c in results["cases"]
            if eval_score.case_score(c, set(results["applicable"]))[0] != "unfinished"}


def partial_score(results, min_coverage=None):
    """Score (0-100) of one scripted_results run over the cases that finished, or None when fewer than min_coverage
    (default config.BENCHMARK_MIN_COVERAGE) of its cases finished."""
    min_coverage = config.BENCHMARK_MIN_COVERAGE if min_coverage is None else min_coverage
    total = len(results["cases"])
    done = _finished_ids(results)
    if not total or len(done) / total < min_coverage:
        return None
    out = _scoring_modules()[1].score({"cases": results["cases"]}, results["applicable"], ids=done)
    return None if out["score"] is None else round(out["score"] * 100, 2)


def partial_compare(before, after, min_coverage=None):
    """Before and after scores (0-100) of two scripted_results runs over the cases that finished in both.

    Returns {"before", "after", "cases_scored", "cases_total"}. Raises RuntimeError("incomplete, N of M ...") when the
    shared finished cases are fewer than min_coverage (default config.BENCHMARK_MIN_COVERAGE) of the cases."""
    min_coverage = config.BENCHMARK_MIN_COVERAGE if min_coverage is None else min_coverage
    eval_score = _scoring_modules()[1]
    total = max(len(before["cases"]), len(after["cases"]))
    shared = _finished_ids(before) & _finished_ids(after)
    if not total or len(shared) / total < min_coverage:
        stopped = " (stopped at the usage limit)" if before["usage_limit"] or after["usage_limit"] else ""
        raise RuntimeError(f"incomplete, {len(shared)} of {total} test cases finished in both runs{stopped}")
    applicable = set(before["applicable"]) | set(after["applicable"])
    scores = [eval_score.score({"cases": r["cases"]}, applicable, ids=shared)["score"] for r in (before, after)]
    if any(s is None for s in scores):
        raise RuntimeError("benchmark has no scorable test case")
    return {"before": round(scores[0] * 100, 2), "after": round(scores[1] * 100, 2), "cases_scored": len(shared),
            "cases_total": total}


def default_runner(repo, eval_file=None, score_set=False, partial=False):
    """run_benchmark(skill, rev, timeout=None) -> score or None, via the scripted runner and score in a throwaway
    worktree at rev. timeout caps each claude run in seconds (default config.BENCHMARK_TIMEOUT_SECONDS).
    eval_file pins the definition file every run reads (default: the skill's eval.json in this checkout).
    score_set scores only the capped score set (select_score_set); a learning apply sets it.
    partial: return the per-case scripted_results dict instead of a score, so unfinished cases do not void the run."""
    scorer = scripted_results if partial else scripted_score
    def run_benchmark(skill, rev, timeout=None):
        definition = Path(eval_file) if eval_file else eval_path(skill)
        if not definition.is_file():
            return None  # no benchmark definition: nothing to compare, and no model call
        tmp = Path(tempfile.mkdtemp(prefix=config.RUN_DIR_PREFIX + "bench-"))
        wt = tmp / "wt"
        try:
            p = subprocess.run(["git", "worktree", "add", "--detach", str(wt), rev], cwd=repo, capture_output=True,
                               text=True)
            if p.returncode:
                raise RuntimeError(f"git worktree add {rev}: {(p.stderr or p.stdout).strip()[-ERROR_TAIL_CHARS:]}")
            # Merged history is still checkout-supplied config: hooks/MCP would run even with Bash denied.
            strip_claude_config(wt)
            return scorer(skill, wt, definition, tmp / "runs", os.environ.get("CLAUDE_BIN", "claude"),
                          timeout or config.BENCHMARK_TIMEOUT_SECONDS, score_set=score_set)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(wt)], cwd=repo, capture_output=True)
            shutil.rmtree(tmp, ignore_errors=True)
    return run_benchmark


# --- manual command ------------------------------------------------------------------------------------------------

def manual_listing(repo, number):
    """A one-PR listing for run(), built from the merged learning change record that names pr:<number>; [] when none.

    The record gives the target (touched_units skill:<name>), merge commit and repo. The synthetic Learning-Ids trailer
    marks the PR as fresh so run() scores it; nothing here is read from the network."""
    folder = Path(repo) / change_records_path().relative_to(SHARED_ROOT.parent)
    for path in sorted(folder.glob("chg-*.json")):
        try:
            rec = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or rec.get("lane") != "learnings" or f"pr:{number}" not in (rec.get("source_refs") or []):
            continue
        targets = [unit[len("skill:"):] for unit in rec.get("touched_units") or [] if isinstance(unit, str) and unit.startswith("skill:")]
        target = next((candidate for candidate in targets if config.scorable(candidate, SHARED_ROOT)), targets[0] if targets else None)
        if not (target and rec.get("merged_sha")):
            continue
        url = f"https://github.com/{rec['target_repo']}/pull/{number}" if rec.get("target_repo") else None
        return [{"number": int(number), "state": "MERGED", "head_branch": config.LANE_BRANCH_PREFIX + target,
                 "url": url, "merge_sha": rec["merged_sha"], "labels": [config.LANE_LABEL],
                 "commit_messages": ["manual score\n\nLearning-Ids: manual"]}]
    return []


def commit_main(args):
    """`lane_benchmark.py commit <skill> <sha> [--base REV] [--repo PATH]`: score one apply (base..sha, default sha^..sha)
    before and after (a real model run). Runs hold one lock (config.BENCHMARK_RUN_LOCK in the lane state dir), so two
    background benchmarks run one after the other, never side by side."""
    base = getattr(args, "base", None)
    if (not re.fullmatch(r"[0-9a-f]{7,40}", args.sha) or (base and not re.fullmatch(r"[0-9a-f]{7,40}\^?", base))
            or not config.scorable(args.skill, SHARED_ROOT)):
        print(f"error: need a commit sha and a scorable skill, got {args.skill!r} {args.sha!r}", file=sys.stderr)
        return 2
    with _locked(Path(config.state_dir()) / config.BENCHMARK_RUN_LOCK):
        record = score_commit(args.skill, args.sha, args.repo, base=base)
    if record["status"] == "scored":
        print(f"{record['target']} {args.sha[:config.SHORT_SHA_WIDTH]}: {_fmt(record['before'])} -> {_fmt(record['after'])} "
              f"(threshold {_fmt(record['threshold'])}){' SCORE DROP' if record['dropped'] else ''}")
    else:
        print(f"{record['target']} {args.sha[:config.SHORT_SHA_WIDTH]}: {record['status']}" + (f": {record['error']}" if record.get("error") else ""))
    return 1 if record["status"] == "error" else 0


def main(argv=None):
    """`lane_benchmark.py score <PR number> [--repo PATH]`: the manual command.

    Scores one merged learning PR's skill at the merge commit's parent and at the merge commit (a real model run, never
    started by a hook or the lane), stores the result in the benchmark state file and prints the digest lines. A drop of
    config.BENCHMARK_DROP_POINTS or more prints the revert command; it is never run.
    `lane_benchmark.py commit <skill> <sha> [--repo PATH]`: the post-apply run, started by interactive_run.apply."""
    import argparse
    ap = argparse.ArgumentParser(description="Score a skill before and after a change (manual or post-apply).")
    sub_parsers = ap.add_subparsers(dest="command", required=True)
    score_ap = sub_parsers.add_parser("score")
    score_ap.add_argument("pr", help="merged learning PR number")
    score_ap.add_argument("--repo", default=str(REPO), help="main checkout holding attribution/change-records")
    commit_ap = sub_parsers.add_parser("commit")
    commit_ap.add_argument("skill")
    commit_ap.add_argument("sha", help="the apply commit (the last one of a session)")
    commit_ap.add_argument("--base", help="the before rev (default <sha>^): the parent of a session's first apply commit")
    commit_ap.add_argument("--repo", default=str(REPO), help="checkout holding the commit")
    args = ap.parse_args(argv)
    if args.command == "commit":
        return commit_main(args)
    if not args.pr.isdigit():
        print(f"error: PR number must be digits, got {args.pr!r}", file=sys.stderr)
        return 2
    listing = manual_listing(args.repo, args.pr)
    if not listing:
        print(f"error: no merged learning change record for PR #{args.pr} in {args.repo}", file=sys.stderr)
        return 1
    out = run(listing, ["manual"], default_runner(args.repo), repo=args.repo, ignore_cap=True)
    lines = render(out["records"]) + render_deferred(out["deferred"]) + [f"error: {error}" for error in out["errors"]]
    print("\n".join(lines) or f"PR #{args.pr}: nothing to score (already scored or no skill)")
    return 1 if out["errors"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
