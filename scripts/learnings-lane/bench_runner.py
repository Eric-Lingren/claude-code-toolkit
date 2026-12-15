#!/usr/bin/env python3
"""bench_runner.py: crash-safe parallel runner for skill benchmark test cases. Uses the user's claude subscription; no API key.

Usage: bench_runner.py CASES.json --run-dir DIR [--claude BIN] [--parallel 4] [--timeout SECS]

What: CASES.json is {"cases": [{"id", "prompt"}]}. Each unfinished case runs `claude -p --output-format json` (prompt on
  stdin), at most --parallel (default 4, capped at 4) at a time. A finished case is saved at once as DIR/cases/<id>.json
  (write to a temp file, then rename), so a killed run resumes: re-running skips saved cases and runs only the rest.
  Real usage from claude's JSON output (usage, total_cost_usd) is appended per case to DIR/run.log.jsonl.
  A case whose claude call fails, times out or reports is_error is not saved and counts as unfinished.
  Once a call fails with usage_limit_reached, no further case is started (they would all fail the same way); the result
  then carries "usage_limit": true and says so in its message.
  Output (stdout JSON): complete -> {"complete": true, "total", "usage": {summed tokens}, "cost_usd"}, exit 0.
  Not complete -> {"complete": false, "message": "incomplete, N of M test cases"}, exit 2. No score is ever printed here;
  scoring is eval_score.py over the saved results.
  Isolated mode (run(isolate=...)): the whole skill workflow runs in a throwaway git worktree at the run's ref; see
  worktree_run.py. Each case also writes DIR/cases/<id>.run.json (branch, commands, files written, service calls).
Who: the learnings lane benchmark path (improve-skill-benchmarks).
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from procgroup import run_killpg  # noqa: E402

MAX_PARALLEL = 4
NO_CAPTURE_ENV = "BENCH_NO_LEARNING_CAPTURE"
ERROR_TAIL_CHARS = 300
USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
# claude -p prints this error code once the subscription's usage limit is hit; every later call fails the same way.
USAGE_LIMIT_MARK = "usage_limit_reached"
_log_lock = threading.Lock()


def case_path(run_dir, cid):
    return Path(run_dir) / "cases" / f"{cid}.json"


def run_case(case, claude, timeout, extra_args=(), cwd=None, env=None):
    """(result_dict, None) on success, (None, error) on failure. extra_args are appended to the claude command.
    env, when given, is the base environment of the claude process. Every benchmark run sets NO_CAPTURE_ENV so the
    skills' learning-capture tail (scripts/learning/capture-gate.sh) never starts capture-learning."""
    env = dict(os.environ if env is None else env)
    env[NO_CAPTURE_ENV] = "1"
    try:
        p = run_killpg([claude, "-p", "--output-format", "json", *extra_args], input=case["prompt"].encode(),
                       timeout=timeout, cwd=cwd, env=env)
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except OSError as e:
        return None, f"cannot run claude: {e}"
    text = p.stdout.decode("utf-8", "replace")
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip()
        return None, f"exit {p.returncode}: {err[-ERROR_TAIL_CHARS:] or text.strip()[-ERROR_TAIL_CHARS:] or 'no output'}"
    try:
        out = json.loads(text)
    except ValueError:
        return None, "claude output is not JSON"
    if not isinstance(out, dict) or out.get("is_error"):
        return None, "claude reported an error"
    return out, None


def model_of(extra_args):
    """The value after --model in the claude args, or None."""
    args = list(extra_args)
    return args[args.index("--model") + 1] if "--model" in args[:-1] else None


def save(run_dir, case, out):
    path = case_path(run_dir, case["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"id": case["id"], "output": out}))
    os.replace(tmp, path)


def log_usage(run_dir, case, out, model=None):
    rec = {"id": case["id"], "model": model, "usage": out.get("usage") or {}, "cost_usd": out.get("total_cost_usd"),
           "model_usage": out.get("modelUsage") or {}, "duration_ms": out.get("duration_ms"),
           "skill": case.get("skill"), "ended_at": time.time()}
    with _log_lock, open(Path(run_dir) / "run.log.jsonl", "a") as f:
        f.write(json.dumps(rec) + "\n")


def run(cases, run_dir, claude="claude", parallel=MAX_PARALLEL, timeout=None, extra_args=(), cwd=None, isolate=None):
    """isolate: optional callable (case, run_dir, claude, timeout, extra_args) -> (result, error) that runs the case in
    a throwaway worktree with a run record (worktree_run.isolated_runner). Without it the case runs in cwd as before."""
    parallel = max(1, min(parallel, MAX_PARALLEL))
    Path(run_dir).mkdir(parents=True, exist_ok=True)
    todo = [c for c in cases if not case_path(run_dir, c["id"]).exists()]
    limit_hit = threading.Event()

    def work(case):
        if limit_hit.is_set():
            return  # past the usage limit every call fails at once: start no more
        if isolate:
            out, err = isolate(case, run_dir, claude, timeout, extra_args)
        else:
            out, err = run_case(case, claude, timeout, extra_args, cwd)
        if err:
            if USAGE_LIMIT_MARK in err:
                limit_hit.set()
            print(f"case {case['id']} failed: {err}", file=sys.stderr)
            return
        log_usage(run_dir, case, out, model_of(extra_args))
        save(run_dir, case, out)

    with ThreadPoolExecutor(max_workers=parallel) as ex:
        list(ex.map(work, todo))
    done = [c for c in cases if case_path(run_dir, c["id"]).exists()]
    total = len(cases)
    if len(done) < total:
        res = {"complete": False, "message": f"incomplete, {len(done)} of {total} test cases"}
        if limit_hit.is_set():
            res.update(usage_limit=True, message=res["message"] + " (stopped at the usage limit)")
        return res
    usage, cost = {k: 0 for k in USAGE_KEYS}, 0.0
    for c in cases:
        out = json.loads(case_path(run_dir, c["id"]).read_text())["output"]
        for k in USAGE_KEYS:
            usage[k] += int((out.get("usage") or {}).get(k) or 0)
        cost += float(out.get("total_cost_usd") or 0)
    return {"complete": True, "total": total, "usage": usage, "cost_usd": cost}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run benchmark test cases with resume.")
    ap.add_argument("cases")
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--claude", default=os.environ.get("CLAUDE_BIN", "claude"))
    ap.add_argument("--parallel", type=int, default=MAX_PARALLEL)
    ap.add_argument("--timeout", type=float, default=None)
    a = ap.parse_args(argv)
    cases = json.loads(Path(a.cases).read_text()).get("cases") or []
    res = run(cases, a.run_dir, a.claude, a.parallel, a.timeout)
    print(json.dumps(res))
    return 0 if res["complete"] else 2


if __name__ == "__main__":
    sys.exit(main())
