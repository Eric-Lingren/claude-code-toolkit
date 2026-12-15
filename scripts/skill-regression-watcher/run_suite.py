#!/usr/bin/env python3
"""Run one skill's regression suite: the entry point behind an accepted Regression Queue run.

Usage: run_suite.py SKILL [--repo DIR]

Scores SKILL at HEAD of the repo with the learnings-lane scripted benchmark (simulator runs, scripted checks and
judge votes; the score is computed by script), then records the run. regression_queue.py claim is written first (it
is the run time for the cooldown), finish after with the score or the error. Prints the result line; exit 0 scored,
1 error, 2 skill has no benchmark. bench_runner.py is not called directly: it takes a CASES.json plus --run-dir and
only runs cases, it does not build them from a skill's eval.json.
Tests: scripts/tests/test_skill_regression_watcher.py.
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
LANE = os.path.normpath(os.path.join(HERE, "..", "learnings-lane"))
if LANE not in sys.path:
    sys.path.insert(0, LANE)
import lane_benchmark  # noqa: E402
import regression_queue  # noqa: E402

REPO = os.path.normpath(os.path.join(HERE, "..", "..", ".."))


def parser():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("skill")
    ap.add_argument("--repo", default=os.environ.get("SKILL_REGRESSION_WATCHER_REPO") or REPO)
    return ap


def run(skill, repo, runner=None):
    """Claim, score, finish. Returns (exit code, result line)."""
    regression_queue.append_run(repo, skill, int(time.time()), "claimed")
    try:
        score = (runner or lane_benchmark.default_runner(repo))(skill, "HEAD")
    except Exception as error:  # noqa: BLE001 - recorded and reported; the queue must not stay claimed without a result
        result = f"error: {error}"
        regression_queue.append_run(repo, skill, int(time.time()), "done", result)
        return 1, f"{skill}: {result}"
    except BaseException:  # interrupt/exit: record the finish, then let it propagate
        regression_queue.append_run(repo, skill, int(time.time()), "done", "error: interrupted")
        raise
    if score is None:
        result = "no benchmark definition"
        regression_queue.append_run(repo, skill, int(time.time()), "done", result)
        return 2, f"{skill}: {result}"
    result = f"score {score}"
    regression_queue.append_run(repo, skill, int(time.time()), "done", result)
    return 0, f"{skill}: {result}"


def main(argv=None):
    args = parser().parse_args(argv)
    code, line = run(args.skill, args.repo)
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
