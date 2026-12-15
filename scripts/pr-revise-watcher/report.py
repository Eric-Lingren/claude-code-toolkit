#!/usr/bin/env python3
"""Report of the pr-revise watcher: durations, failures, timeouts and collision events.

Reads the event log (revise_events) and each run's pipeline result (<run dir>/out/run.json).
Prints, per run: launch -> end wall time (from the run_started and run_done / run_failed events),
the pipeline's own duration and its per-step durations. Then failures by step, timeouts (kept
apart from other failures) and the two collision event counts. The review watcher has its own
report (review-watcher/report.py); this one does not touch it.

Usage: report.py [--repo R] [--pr N] [--json]
Test hook: PR_REVISE_WATCHER_HOME relocates the log and run dirs.
"""
import argparse
import json
import os
import sys

import config  # first: puts the shared core on sys.path
import event_log  # noqa: E402
import revise_events as ev  # noqa: E402
import run_supervision  # noqa: E402

COLLISIONS = (ev.STARTED_WITH_UNCOMMITTED_WORK, ev.EDITS_APPEARED_MID_RUN)
LABELS = {ev.STARTED_WITH_UNCOMMITTED_WORK: "started with uncommitted work",
          ev.EDITS_APPEARED_MID_RUN: "edits appeared mid-run"}


def _result(runs_dir, request_id):
    try:
        rdir = config.pipeline_dir(run_supervision.run_dir(runs_dir, request_id))
        with open(os.path.join(rdir, "run.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def build(events, runs_dir):
    runs = {}
    for e in events:
        if e["type"] in (ev.RUN_STARTED, ev.RUN_DONE, ev.RUN_FAILED):
            r = runs.setdefault(e["request_id"], {
                "request_id": e["request_id"], "repo": e["repo"], "pr": e["pr"],
                "state": "running", "launch_to_end_s": None})
            if e["type"] == ev.RUN_STARTED:
                r["started"] = e["ts"]
            else:
                r["state"] = "done" if e["type"] == ev.RUN_DONE else "failed"
                r["ended"] = e["ts"]
                r["timed_out"] = bool(e.get("data", {}).get("timeout"))
    rows = []
    by_step = {}
    for r in runs.values():
        if r.get("started") and r.get("ended"):
            r["launch_to_end_s"] = (event_log.parse_ts(r["ended"])
                                    - event_log.parse_ts(r["started"])).total_seconds()
        result = _result(runs_dir, r["request_id"])
        r["duration_s"] = result.get("duration_s")
        r["steps"] = result.get("steps") or {}
        if r["state"] == "failed" and not r.get("timed_out"):
            for f in result.get("failures") or []:
                by_step[f["step"]] = by_step.get(f["step"], 0) + 1
        rows.append(r)
    collisions = {t: sum(1 for e in events if e["type"] == t) for t in COLLISIONS}
    return {"runs": rows,
            "timeouts": sum(1 for r in rows if r.get("timed_out")),
            "failures": sum(1 for r in rows if r["state"] == "failed" and not r.get("timed_out")),
            "failures_by_step": by_step, "collisions": collisions}


def _s(v):
    return "-" if v is None else f"{v:g}s"


def render(report):
    lines = []
    if not report["runs"]:
        lines.append("(no runs)")
    for r in report["runs"]:
        lines.append(f"{r['repo']}#{r['pr']}  {r['request_id']}  [{r['state']}"
                     f"{', timeout' if r.get('timed_out') else ''}]")
        lines.append(f"  launch->end {_s(r['launch_to_end_s'])}  pipeline {_s(r['duration_s'])}")
        if r["steps"]:
            lines.append("  steps: " + ", ".join(
                f"{name} {_s(s.get('duration_s'))}" for name, s in r["steps"].items()))
    lines.append("")
    lines.append(f"Timeouts: {report['timeouts']}  Failures (other): {report['failures']}")
    if report["failures_by_step"]:
        lines.append("Failures by step: " + ", ".join(
            f"{k} {v}" for k, v in sorted(report["failures_by_step"].items())))
    for t in COLLISIONS:
        lines.append(f"{LABELS[t]}: {report['collisions'][t]}")
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description="pr-revise watcher report")
    p.add_argument("--repo")
    p.add_argument("--pr", type=int)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    events = [e for e in ev.log().read()
              if (not args.repo or e["repo"] == args.repo) and (args.pr is None or e["pr"] == args.pr)]
    rep = build(events, config.RUNS_DIR)
    print(json.dumps(rep, indent=2) if args.json else render(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
