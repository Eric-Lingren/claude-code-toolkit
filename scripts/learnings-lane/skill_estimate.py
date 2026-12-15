#!/usr/bin/env python3
"""skill_estimate.py: measured token and time estimate per skill, from the bench_runner usage log.

What: estimate(skill, log_paths, probe=None) averages per suite run (one log file = one suite run; its records,
  one per `claude -p` call, are summed) the skill's records (run.log.jsonl records carrying
  "skill", "model_usage" keyed by model name, "duration_ms"). Returns
  {"status": "measured", "runs", "tokens": {"sonnet", "haiku", "other"}, "minutes"} per average run.
  A skill with no history returns {"status": "unmeasured", "probe": {...}}, the probe figure coming from
  probe() (a small probe run; default probe_run() calls claude once). Same shape for the probe figure:
  {"tokens": {...}, "minutes"}.
  format_estimate() renders one line for prompts.
Who: the pr-revise watcher prompt and compaction read format_estimate(estimate(...)).
"""
import json
import subprocess
import sys
import time
from pathlib import Path

TOKEN_KEYS = ("inputTokens", "outputTokens", "cacheReadInputTokens", "cacheCreationInputTokens")
PROBE_PROMPT = "Reply with the single word ok."


def family(model):
    name = str(model).lower()
    for fam in ("sonnet", "haiku"):
        if fam in name:
            return fam
    return "other"


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def read_records(log_paths):
    for path in log_paths:
        try:
            lines = Path(path).read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict):
                yield rec


def probe_run(claude="claude", timeout=120):
    """One tiny real call; figures from its JSON envelope. Raises on failure."""
    start = time.time()
    p = subprocess.run([claude, "-p", "--output-format", "json"], input=PROBE_PROMPT.encode(),
                       capture_output=True, timeout=timeout)
    out = json.loads(p.stdout.decode("utf-8", "replace"))
    tokens = {"sonnet": 0, "haiku": 0, "other": 0}
    for model, u in (out.get("modelUsage") or {}).items():
        tokens[family(model)] += sum(_num(u.get(k)) for k in TOKEN_KEYS)
    ms = out.get("duration_ms") or (time.time() - start) * 1000
    return {"tokens": tokens, "minutes": round(ms / 60000, 2)}


def estimate(skill, log_paths, probe=None):
    """Average per suite run: each log file is one suite run, its records one per `claude -p` call."""
    suites = []
    for path in log_paths:
        recs = [r for r in read_records([path]) if r.get("skill") == skill and r.get("model_usage")]
        if recs:
            suites.append(recs)
    if not suites:
        return {"status": "unmeasured", "probe": (probe or probe_run)()}
    tokens = {"sonnet": 0, "haiku": 0, "other": 0}
    suite_ms = []
    for recs in suites:
        for r in recs:
            for model, u in r["model_usage"].items():
                tokens[family(model)] += sum(_num(u.get(k)) for k in TOKEN_KEYS)
        ms = sum(_num(r.get("duration_ms")) for r in recs)
        if ms:
            suite_ms.append(ms)
    n = len(suites)
    minutes = round(sum(suite_ms) / len(suite_ms) / 60000, 2) if suite_ms else None
    return {"status": "measured", "runs": n, "tokens": {k: round(v / n) for k, v in tokens.items()},
            "minutes": minutes}


def format_estimate(est):
    if est["status"] == "measured":
        t, head, mins = est["tokens"], f"measured over {est['runs']} suite runs", est["minutes"]
    else:
        t, head, mins = est["probe"]["tokens"], "unmeasured, probe run", est["probe"]["minutes"]
    mins_txt = "unmeasured" if mins is None else f"~{mins} min"
    return (f"{head}: sonnet {t['sonnet']} tok, haiku {t['haiku']} tok, "
            f"opus/other {t.get('other', 0)} tok, {mins_txt}")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2:
        print("usage: skill_estimate.py SKILL RUN_LOG...", file=sys.stderr)
        return 2
    print(json.dumps(estimate(argv[0], argv[1:])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
