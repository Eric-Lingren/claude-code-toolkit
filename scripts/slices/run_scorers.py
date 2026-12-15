#!/usr/bin/env python3
"""run_scorers.py - score slice specs with the slice-scorer agent.

  run_scorers.py --config bot.json --specs specs.json --results results.json
                 [--only S2 S3]

config   output of bot_config.py (prompt_text and adapter_text are used)
specs    JSON list of slice specs
results  written as {slice_id: {complexity, explanation, review_flags}}

Each slice gets one headless `claude -p --agent slice-scorer` run with no tools.
The bot prompt goes in verbatim on stdin, so no model has to retype it.
--only scores just the named slices, for re-split and edit rounds. Any failed
or malformed score exits 1 and writes nothing.
"""
import argparse
import concurrent.futures
import json
import subprocess
import sys
import tempfile
from pathlib import Path

COMMAND = ["claude", "-p", "--agent", "slice-scorer", "--tools", "", "--strict-mcp-config"]
TIMEOUT_SECONDS = 500
PARALLEL = 6
FIELDS = {"complexity", "explanation", "review_flags"}


def parse_score(output):
    """Return the score object found in the agent's output."""
    score = json.loads(output[output.index("{"):output.rindex("}") + 1])
    complexity = score.get("complexity")
    if (set(score) != FIELDS or type(complexity) is not int or not 1 <= complexity <= 10
            or not isinstance(score["explanation"], str)
            or not isinstance(score["review_flags"], list)
            or not all(isinstance(flag, str) for flag in score["review_flags"])):
        raise ValueError("score does not match slice-score-schema.json")
    return score


def score_slice(config, spec, workdir):
    prompt = (f"{config['prompt_text']}\n\n{config['adapter_text']}\n\n"
              f"Slice spec:\n{json.dumps(spec, indent=2)}\n")
    result = subprocess.run(COMMAND, input=prompt, capture_output=True, text=True,
                            timeout=TIMEOUT_SECONDS, cwd=workdir)
    if result.returncode != 0:
        raise ValueError(f"claude exited {result.returncode}: {result.stderr.strip()[:300]}")
    return parse_score(result.stdout)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("config", "specs", "results"):
        parser.add_argument(f"--{name}", required=True)
    parser.add_argument("--only", nargs="+")
    args = parser.parse_args(argv)
    try:
        config = json.loads(Path(args.config).read_text())
        specs = json.loads(Path(args.specs).read_text())
        if args.only:
            unknown = set(args.only) - {spec["id"] for spec in specs}
            if unknown:
                raise ValueError(f"unknown slice id: {', '.join(sorted(unknown))}")
            specs = [spec for spec in specs if spec["id"] in args.only]
        results, failures = {}, []
        with tempfile.TemporaryDirectory() as workdir, \
                concurrent.futures.ThreadPoolExecutor(PARALLEL) as pool:
            jobs = {spec["id"]: pool.submit(score_slice, config, spec, workdir) for spec in specs}
            for slice_id, job in jobs.items():
                try:
                    results[slice_id] = job.result()
                except (OSError, ValueError, subprocess.TimeoutExpired) as err:
                    failures.append(f"{slice_id}: {err}")
    except (OSError, ValueError, KeyError, TypeError) as err:
        print(f"run_scorers: {err}", file=sys.stderr)
        return 1
    if failures:
        print("run_scorers: " + "; ".join(failures), file=sys.stderr)
        return 1
    Path(args.results).write_text(json.dumps(results, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
