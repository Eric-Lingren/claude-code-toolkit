#!/usr/bin/env python3
"""lane_cost.py: model cost of a lane run, for the digest.

What: headless `claude -p` calls run with --output-format json report total_cost_usd in their result envelope.
  unwrap(stdout) returns the envelope's "result" text and appends the cost to the file named by the
  LANE_COST_FILE env var (one JSON line per call). Anything that is not a result envelope (plain text, other
  JSON) is returned unchanged and records nothing, so a caller works the same with or without the flag.
  total(path) -> (usd, calls). format_run_stats() renders the digest's "run:" line.
Who: validator_stage.py unwraps its claude output through unwrap(). Nothing automated sets LANE_COST_FILE or reads
  total(); a caller that wants a run cost sets the env var and reads total().
Only calls made through unwrap are counted.
"""
import json
import os
from pathlib import Path

COST_FILE_ENV = "LANE_COST_FILE"
COST_FILE_NAME = "lane-cost.jsonl"


def record(usd, path=None, model=None):
    """Append one call's cost. No path (env unset) or no cost: nothing is written. Never raises."""
    path = path or os.environ.get(COST_FILE_ENV)
    if not path or not isinstance(usd, (int, float)) or isinstance(usd, bool):
        return
    try:
        with open(path, "a") as handle:
            handle.write(json.dumps({"usd": usd, "model": model}) + "\n")
    except OSError:
        pass


def unwrap(stdout, model=None):
    """Result text of a claude --output-format json envelope (recording its cost and the model passed); anything else unchanged."""
    try:
        env = json.loads(stdout)
    except (TypeError, ValueError):
        return stdout
    if not (isinstance(env, dict) and env.get("type") == "result" and "result" in env):
        return stdout
    record(env.get("total_cost_usd"), model=model)
    result = env["result"]
    return result if isinstance(result, str) else json.dumps(result)


def total(path):
    """(summed usd, number of recorded calls). A missing or partly unreadable file counts what it can."""
    usd, calls = 0.0, 0
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return 0.0, 0
    for line in lines:
        try:
            amount = json.loads(line).get("usd")
        except (ValueError, AttributeError):
            continue
        if isinstance(amount, (int, float)) and not isinstance(amount, bool):
            usd += amount
            calls += 1
    return usd, calls


def format_duration(seconds):
    whole_seconds = int(round(seconds))
    if whole_seconds >= 3600:
        return f"{whole_seconds // 3600}h{whole_seconds % 3600 // 60:02d}m{whole_seconds % 60:02d}s"
    if whole_seconds >= 60:
        return f"{whole_seconds // 60}m{whole_seconds % 60:02d}s"
    return f"{whole_seconds}s"


def format_run_stats(wall_seconds, cost_usd, calls):
    cost = f"cost ${cost_usd:.2f} ({calls} model calls)" if calls else "cost not recorded"
    return f"run: {format_duration(wall_seconds)} wall, {cost}"
