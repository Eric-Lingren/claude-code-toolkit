#!/usr/bin/env python3
"""Per-skill correction rate per week.

What: rate = learnings that improve a skill / runs of that skill. Learnings come
  from unified-learnings.jsonl (timestamp + improves); runs are the summed `mix`
  counts across every per-host snapshots-<host>.json (cc-usage-benchmark.py's
  load_run_counts).
When: weekly quality check on skills; prints JSON for a target ISO week.

Rules:
  - A skill is alarm-eligible only with >= MIN_RUNS runs in its window.
  - The window starts at the target week alone and widens one week at a time
    (up to MAX_WEEKS, trailing) until it reaches MIN_RUNS. Still short at
    MAX_WEEKS -> reported with its rate but never alarmable.
  - Learnings with no `improves` are excluded from rates; they are reported as
    `unattributed`, counted over the widest (MAX_WEEKS) window.
  - hook-audit.jsonl is not used as a quality signal.

Usage:
  correction-rate.py [--week 2026-W45] [--report-dir DIR] [--learnings FILE]
    [--decision-log FILE]
"""
import argparse
import datetime
import importlib.util
import json
import os
import sys
from pathlib import Path

MIN_RUNS = 10
MAX_WEEKS = 4
TREND_WEEKS = 4

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LEARNINGS = os.path.join(HERE, "..", "..", "learnings",
                                 "unified-learnings.jsonl")
DEFAULT_DECISION_LOG = os.path.join(
    os.environ.get("PR_REVISE_WATCHER_HOME")
    or os.path.expanduser("~/.local/state/pr-revise-watcher"), "decision-log.jsonl")


def iso_week(ts):
    """'2026-11-03T10:00:00Z' -> '2026-W45'; None when unparseable."""
    try:
        d = datetime.date.fromisoformat(str(ts)[:10])
    except ValueError:
        return None
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def weeks_back(week, n):
    """The n ISO weeks ending at `week`, newest first."""
    y, w = week.split("-W")
    monday = datetime.date.fromisocalendar(int(y), int(w), 1)
    out = []
    for i in range(n):
        yy, ww, _ = (monday - datetime.timedelta(weeks=i)).isocalendar()
        out.append(f"{yy}-W{ww:02d}")
    return out


def load_learnings(path):
    """Parsed rows of a jsonl file; missing file or bad lines are skipped."""
    rows = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows
    for line in lines:
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def load_events(path):
    """Parsed event dicts of a lane-events jsonl file; a missing file, bad lines and non-objects are skipped."""
    events = []
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return events
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def load_run_counts(report_dir=None):
    """{skill: {week: runs}} summed over every host's snapshot file."""
    spec = importlib.util.spec_from_file_location(
        "cc_usage_benchmark", os.path.join(HERE, "cc-usage-benchmark.py"))
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    return bench.load_run_counts(report_dir)


def compute(learnings, run_counts, week):
    """Correction rate per skill for the window ending at `week`."""
    horizon = weeks_back(week, MAX_WEEKS)
    per_skill = {}  # skill -> {week: learnings}
    unattributed = 0
    for row in learnings:
        wk = iso_week(row.get("timestamp"))
        if wk not in horizon:
            continue
        skill = row.get("improves")
        if not skill:
            unattributed += 1
            continue
        per_skill.setdefault(skill, {}).setdefault(wk, 0)
        per_skill[skill][wk] += 1

    skills = {}
    for skill in sorted(set(per_skill) | set(run_counts)):
        runs_by_wk = run_counts.get(skill, {})
        learn_by_wk = per_skill.get(skill, {})
        for n in range(1, MAX_WEEKS + 1):
            window = horizon[:n]
            runs = sum(runs_by_wk.get(w, 0) for w in window)
            if runs >= MIN_RUNS:
                break
        learned = sum(learn_by_wk.get(w, 0) for w in window)
        skills[skill] = {
            "learnings": learned,
            "runs": runs,
            "window_weeks": n,
            "rate": learned / runs if runs else None,
            "alarmable": runs >= MIN_RUNS,
        }
    return {"week": week, "skills": skills, "unattributed": unattributed}


def weeks_forward(week, count):
    """The `count` ISO weeks after `week`, oldest first."""
    year, number = week.split("-W")
    monday = datetime.date.fromisocalendar(int(year), int(number), 1)
    out = []
    for step in range(1, count + 1):
        iso_year, iso_number, _ = (monday + datetime.timedelta(weeks=step)).isocalendar()
        out.append(f"{iso_year}-W{iso_number:02d}")
    return out


def fix_trends(learnings, run_counts):
    """Per applied fix: weekly correction rate for TREND_WEEKS weeks before and after the apply week.

    Only rows with status applied and a parseable applied_at count; legacy applied rows without
    applied_at are left out. Rate for a week = learnings improving the fix's skill / runs of that skill
    (None when no runs). The apply week itself is the marker, not a point. recurrences = learnings whose
    attribution_tag is recurrence_of this fix's id. No before/after delta is computed.
    """
    corrections = {}  # skill -> {week: count}
    recurrences = {}  # fix id -> count
    for row in learnings:
        week = iso_week(row.get("timestamp"))
        if row.get("improves") and week:
            by_week = corrections.setdefault(row["improves"], {})
            by_week[week] = by_week.get(week, 0) + 1
        tag = row.get("attribution_tag") or {}
        if tag.get("kind") == "recurrence_of" and tag.get("ref"):
            recurrences[tag["ref"]] = recurrences.get(tag["ref"], 0) + 1

    def point(skill, week):
        runs = run_counts.get(skill, {}).get(week, 0)
        learned = corrections.get(skill, {}).get(week, 0)
        return {"week": week, "learnings": learned, "runs": runs,
                "rate": learned / runs if runs else None}

    trends = []
    for row in learnings:
        skill = row.get("improves")
        marker = iso_week(row.get("applied_at")) if row.get("applied_at") else None
        if row.get("status") != "applied" or not skill or not marker:
            continue
        trends.append({
            "id": row.get("id"), "skill": skill, "applied_at": row["applied_at"],
            "merged_sha": row.get("merged_sha"), "marker_week": marker,
            "before": [point(skill, wk) for wk in reversed(weeks_back(marker, TREND_WEEKS + 1)[1:])],
            "after": [point(skill, wk) for wk in weeks_forward(marker, TREND_WEEKS)],
            "recurrences": recurrences.get(row.get("id"), 0)})
    trends.sort(key=lambda entry: (entry["skill"], entry["applied_at"]))
    return trends


def render_fix_trends(trends):
    """Report lines: a weekly rate series per fix with an apply marker and a recurrence count."""
    if not trends:
        return ["no applied fixes with an applied_at stamp yet"]

    def cell(entry):
        rate = "n/a" if entry["rate"] is None else "%.2f" % entry["rate"]
        return "  %s  rate %s (%d/%d runs)" % (entry["week"], rate, entry["learnings"], entry["runs"])

    lines = []
    for trend in trends:
        lines.append("%s  fix %s  recurrences: %d" % (trend["skill"], trend["id"], trend["recurrences"]))
        lines.extend(cell(point) for point in trend["before"])
        lines.append("  %s  <-- applied" % trend["marker_week"])
        lines.extend(cell(point) for point in trend["after"])
        lines.append("")
    return lines[:-1]


# PR numbers are zero-padded to this width so they sort numerically as strings.
PR_SORT_WIDTH = 12


def _lane_config():
    spec = importlib.util.spec_from_file_location(
        "lane_config", os.path.join(HERE, "..", "learnings-lane", "config.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CR_EVENT = _lane_config().CHANGES_REQUESTED_EVENT


def lane_metrics(learnings, events=None):
    """Learnings-lane health from write-back outcomes, per target and overall, counted per PR.

    A row's outcome: merged = status applied with a merged_sha (set only by the lane write-back);
    rejected = status rejected; changes_requested = status changes_requested (Phase 3 write-back; stays 0
    until then). Rows sharing a pr_url are one PR, so a closed 7-learning PR is one rejected PR, not seven
    rejected learnings. A PR with mixed outcomes counts as merged, else changes_requested, else rejected.
    A row with no pr_url (logged before the URL was stored) counts as a PR of its own.
    Rows flagged pr_process_close (PR closed for a process reason, e.g. a test close) are excluded from the
    rates and counted in process_closed. Rates are over the resolved total of the three outcomes.
    "learnings" keeps the same three counts per learning.
    events (lane-events.jsonl entries, optional): a changes-requested comment becomes a captured learning and the PR
    stays open, so no row ever has status changes_requested and the rate above stays 0. changes_requested_processed
    counts the changes_requested_processed events and changes_requested_processed_prs maps PR number -> events,
    which is where that activity shows.
    """
    def blank():
        return {"merged": 0, "rejected": 0, "changes_requested": 0, "process_closed": 0,
                "learnings": {"merged": 0, "rejected": 0, "changes_requested": 0}}

    prs = {}  # unit key -> {"target", "outcomes": set, "process": bool, "learnings": {outcome: n}}
    for index, row in enumerate(learnings):
        status = row.get("status")
        if status == "applied" and row.get("merged_sha"):
            key = "merged"
        elif status == "rejected":
            key = "rejected"
        elif status == "changes_requested":
            key = "changes_requested"
        else:
            continue
        unit = prs.setdefault(row.get("pr_url") or ("row", index), {
            "target": row.get("improves") or "unknown", "outcomes": set(), "process": False,
            "learnings": {}})
        unit["outcomes"].add(key)
        unit["learnings"][key] = unit["learnings"].get(key, 0) + 1
        if row.get("pr_process_close"):
            unit["process"] = True

    overall, by_target = blank(), {}
    for unit in prs.values():
        for counts in (overall, by_target.setdefault(unit["target"], blank())):
            if unit["process"]:
                counts["process_closed"] += 1
                continue
            for key in ("merged", "changes_requested", "rejected"):
                if key in unit["outcomes"]:
                    counts[key] += 1
                    break
            for key, count in unit["learnings"].items():
                counts["learnings"][key] += count

    def finish(counts):
        total = counts["merged"] + counts["rejected"] + counts["changes_requested"]
        return {**counts, "resolved": total,
                "merge_rate": counts["merged"] / total if total else 0,
                "rejected_rate": counts["rejected"] / total if total else 0,
                "changes_requested_rate": counts["changes_requested"] / total if total else 0}

    out = finish(overall)
    out["by_target"] = {target: finish(counts) for target, counts in sorted(by_target.items())}
    processed = {}
    for event in events or []:
        if event.get("event") == CR_EVENT:
            processed[event.get("pr")] = processed.get(event.get("pr"), 0) + 1
    out["changes_requested_processed"] = sum(processed.values())
    out["changes_requested_processed_prs"] = dict(sorted(processed.items(), key=lambda kv: str(kv[0]).zfill(PR_SORT_WIDTH)))
    return out


def _pr_ref(pr):
    return f"#{pr}" if pr is not None else "unknown PR"


def render_lane_digest(metrics):
    """Digest lines for the lane rates."""
    lines = [
        "lane health: %d PRs resolved" % metrics["resolved"],
        "  merge rate: %.2f (%d PRs)" % (metrics["merge_rate"], metrics["merged"]),
        "  rejected rate: %.2f (%d PRs)" % (metrics["rejected_rate"], metrics["rejected"]),
        "  changes-requested rate: %.2f (%d PRs)" % (
            metrics["changes_requested_rate"], metrics["changes_requested"]),
    ]
    if metrics.get("changes_requested_processed"):
        refs = ", ".join(_pr_ref(pr) + (f" x{count}" if count > 1 else "")
                         for pr, count in metrics["changes_requested_processed_prs"].items())
        lines.append("  changes-requested processed: %d (%s)" % (metrics["changes_requested_processed"], refs))
    if metrics.get("process_closed"):
        lines.append("  excluded from rates: %d PR(s) closed for process reasons" % metrics["process_closed"])
    return lines


def decision_log_metrics(path):
    """Decision-log counts: decisions, overrides, and dropped-but-needed (a reviewer re-raised
    a Fix the user had dropped or declined). Missing log -> zeros."""
    rows = load_learnings(path)
    dbn = {(r.get("pr"), r.get("comment_id"), r.get("of_comment_id"))
           for r in rows if r.get("kind") == "dropped_but_needed"}
    decisions = [r for r in rows if r.get("kind") == "decision"]
    return {"decisions": len(decisions),
            "overrides": sum(1 for r in decisions if r.get("override")),
            "dropped_but_needed": len(dbn)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=(
        "Per-skill correction rate (learnings / runs) for an ISO week. "
        "hook-audit.jsonl is not used as a quality signal."))
    today = datetime.date.today().isocalendar()
    ap.add_argument("--week", default=f"{today[0]}-W{today[1]:02d}")
    ap.add_argument("--report-dir", default=None,
                    help="dir holding snapshots-*.json (default: usage-reports)")
    ap.add_argument("--learnings", default=DEFAULT_LEARNINGS)
    ap.add_argument("--decision-log", default=DEFAULT_DECISION_LOG,
                    help="pr-revise decision log (default: watcher state dir)")
    ap.add_argument("--fix-trends", action="store_true",
                    help="print the per-fix correction-rate trend text and exit")
    args = ap.parse_args(argv)
    if args.fix_trends:
        print("\n".join(render_fix_trends(
            fix_trends(load_learnings(args.learnings), load_run_counts(args.report_dir)))))
        return
    out = compute(load_learnings(args.learnings),
                  load_run_counts(args.report_dir), args.week)
    events = os.path.join(os.path.dirname(os.path.abspath(args.learnings)), "lane-events.jsonl")
    out["lane"] = lane_metrics(load_learnings(args.learnings), load_events(events))
    out["decision_log"] = decision_log_metrics(args.decision_log)
    json.dump(out, sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
