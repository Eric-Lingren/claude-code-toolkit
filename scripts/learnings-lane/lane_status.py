#!/usr/bin/env python3
"""lane_status.py: print the exit bar and the digest log path, or the post-merge metrics line. No network.

Usage: lane_status.py
       lane_status.py --metrics-line [--repo PATH] [--learnings-dir PATH]
       lane_status.py --session-line [--repo PATH]
With no flag it prints the exit bar line and the path of the digest log (config.DIGEST_LOG_FILE in the lane state dir,
tick_record.state_dir, i.e. config.state_dir()).

Metrics line: `--metrics-line` (the post-merge hook's call, after write-back and before the one learnings push) appends ONE
line to the digest log in the state dir and prints it: counts only, "metrics: applied N, verified N, recurred N" (see
metrics_line). No network, no model. The group functions below are kept for their own callers (session_line, tests):
  learnings   learning_metrics(rows): applied, pending (captured or clustered), stale and needs-review (needs-human-review)
              counts, overall and per target skill (the row's `improves`).
  PRs         pr_metrics(records, rows): PRs carrying Learning-Ids, from change records (lane "learnings", one per pr ref).
              merged = those PRs; merge rate = merged / (merged + rejected), where rejected is the distinct pr_url of
              rejected learning rows that no merged PR claims (rows with no pr_url are skipped; a closed PR leaves no change record; process closes are
              left out). reverted = a merged PR whose change_id is named by a later record's `branch:revert/<change_id>`
              ref (what change-revert.sh's branch produces on a merge commit); revert rate = reverted / merged.
  benchmarks  benchmark_metrics(bench, records): score change (before -> after) per scored PR from lane_benchmark's
              state file, plus merged learning PRs on a skill that are not yet scored (status error, deferred or no entry;
              an "unscored" entry, a skill with no benchmark definition, is settled and not listed).
  growth      skill_growth(words, path): words per SKILL.md stored per run in config.SKILL_GROWTH_FILE (newest
              config.SKILL_GROWTH_RUNS_CAP runs) and the delta against the previous run's value.
Benchmark reminders: only merged learning PRs into a scorable skill (config.scorable: an eval.json with
config.MIN_SCORABLE_SCENARIOS or more scenarios) with no scored or unscored entry in the benchmark state file are listed. The digest's benchmarks group lists them,
and `--session-line` (the SessionStart hook hooks/benchmark-reminder.sh) prints one nudge line while any exist and nothing
once each is scored. --session-line reads local files only, never touches the network, never scores, and prints nothing
(exit 0) on any error.
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHARED_ROOT = HERE.parent.parent  # claude-code-shared/
PR_KEY_PREFIX = "pr:"


sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("lane_status_config", HERE / "config.py")
tick_record = load_module("lane_status_tick_record", HERE / "tick_record.py")
exit_bar = load_module("lane_status_exit_bar", HERE / "exit_bar.py")
change_records_path = load_module(
    "lane_status_change_records_path", SHARED_ROOT / "scripts" / "shared" / "change_records_path.py"
).change_records_path
learning_counts = load_module("lane_status_learning_counts", SHARED_ROOT / "scripts" / "shared" / "learning_counts.py")

LEARNINGS_LANE = "learnings"  # change-record lane of a PR whose commits carry Learning-Ids


# --- metrics line (post-merge hook) ---------------------------------------------------------------------------------

def _capped(items):
    """Items joined for one line, at most config.METRICS_LIST_MAX of them, then "+N more"."""
    shown = items[:config.METRICS_LIST_MAX]
    rest = len(items) - len(shown)
    return "; ".join(shown) + (f"; +{rest} more" if rest else "")


def _signed(number):
    return f"{number:+g}"


def _rate(num, den):
    return f"{num / den:.2f}" if den else "n/a"


def _pr_number(url):
    tail = str(url or "").rstrip("/").rsplit("/", 1)[-1]
    return int(tail) if tail.isdigit() else None


def learning_metrics(rows):
    """Counts of applied, pending, stale and needs-review learnings, overall and per target skill.

    pending = status captured (or unset) or clustered:<issue#>; needs_review = needs-human-review. Rejected and invalid rows
    are in none of the four. A row with no `improves` goes under "unassigned". The metrics line reads the same counts
    from the state file (learning_counts.load) instead of rows; both go through learning_counts.count_rows."""
    counts = learning_counts.count_rows(rows)
    return {"total": counts["total"], "by_skill": counts["by_skill"]}


def render_learnings(metrics):
    totals = metrics["total"]
    line = (f"learnings: applied {totals['applied']}, pending {totals['pending']}, stale {totals['stale']}, "
            f"needs-review {totals['needs_review']}")
    parts = [f"{skill} " + " ".join(f"{label} {counts[key]}" for key, label in
                                    (("applied", "applied"), ("pending", "pending"), ("stale", "stale"),
                                     ("needs_review", "needs-review")) if counts[key])
             for skill, counts in metrics["by_skill"].items()]
    return line + (f" (by skill: {_capped(parts)})" if parts else "")


def _learning_pr_key(record):
    refs = record.get("source_refs") or []
    return next((ref for ref in refs if isinstance(ref, str) and ref.startswith(PR_KEY_PREFIX)), None) or record.get("change_id")


def merged_learning_records(records):
    """Change records of merged PRs that carry Learning-Ids (lane "learnings")."""
    return [record for record in records if isinstance(record, dict) and record.get("lane") == LEARNINGS_LANE and record.get("change_id")]


def reverted_change_ids(records):
    """change_ids named by a record's `branch:revert/<change_id>` source ref: the revert rule shared with write-back."""
    return {ref.split("/", 1)[1] for rec in records if isinstance(rec, dict)
            for ref in rec.get("source_refs") or []
            if isinstance(ref, str) and ref.startswith("branch:revert/")}


def pr_metrics(records, rows=(), rejected_urls=None):
    """Merge and revert rate of the PRs carrying Learning-Ids; see the module doc for the definitions.

    The rejected side comes from rejected_urls (the distinct pr_urls of rejected rows, learning_counts.rejected_pr_url:
    what the state file keeps) or, when that is None, from rows. Returns {merged, reverted, rejected, merge_rate,
    revert_rate}; a rate is None with nothing to divide by."""
    merged = {}
    for rec in merged_learning_records(records):
        merged.setdefault(_learning_pr_key(rec), set()).add(rec["change_id"])
    reverted_ids = reverted_change_ids(records)
    reverted = sum(1 for ids in merged.values() if ids & reverted_ids)
    merged_numbers = {
        int(key[len(PR_KEY_PREFIX):])
        for key in merged
        if key.startswith(PR_KEY_PREFIX) and key[len(PR_KEY_PREFIX):].isdigit()
    }
    if rejected_urls is None:
        rejected_urls = [url for url in map(learning_counts.rejected_pr_url, rows) if url]
    # A rejected row with no pr_url (hand-rejected) is no PR and a merged PR claims its own rejected rows.
    rejected = {url for url in rejected_urls if _pr_number(url) is None or _pr_number(url) not in merged_numbers}
    resolved = len(merged) + len(rejected)
    return {"merged": len(merged), "reverted": reverted, "rejected": len(rejected),
            "merge_rate": len(merged) / resolved if resolved else None,
            "revert_rate": reverted / len(merged) if merged else None}


def render_prs(metrics):
    return (f"PRs: {metrics['merged']} merged, {metrics['rejected']} rejected, {metrics['reverted']} reverted "
            f"(merge rate {_rate(metrics['merged'], metrics['merged'] + metrics['rejected'])}, revert rate {_rate(metrics['reverted'], metrics['merged'])})")


def scorable_target(record):
    """The scorable skill (config.scorable) a merged learning change record touched, or None.

    Read from the record's touched_units ("skill:<name>"); first scorable one in record order. A skill with no real
    benchmark definition (the run-tasks, run-task-followups and tasks-to-linear stubs) and a non-skill change give None."""
    if record.get("kind") != "skill":
        return None
    for unit in record.get("touched_units") or []:
        name = unit[len("skill:"):] if isinstance(unit, str) and unit.startswith("skill:") else None
        if name and config.scorable(name, SHARED_ROOT):
            return name
    return None


def benchmark_metrics(bench, records):
    """Score changes per merged learning PR and the merged PRs into a scorable skill that are not yet scored.

    bench: lane_benchmark's stored records {pr number: record}. records: all change records. A merged learning PR counts
    as not scored when its change record touches a scorable skill (scorable_target) and bench has no scored or unscored
    entry for it. Returns {"scored": [{pr, target, before, after, delta, dropped}] (by PR number),
    "not_scored": [pr numbers], "not_scored_targets": {pr number: skill}}."""
    scored = []
    for key, rec in (bench or {}).items():
        if isinstance(rec, dict) and rec.get("status") == "scored" and rec.get("delta") is not None:
            scored.append({"pr": rec.get("pr") if rec.get("pr") is not None else key, "target": rec.get("target"),
                           "before": rec.get("before"), "after": rec.get("after"), "delta": rec.get("delta"),
                           "dropped": bool(rec.get("dropped"))})
    scored.sort(key=lambda entry: int(entry["pr"]) if str(entry["pr"]).isdigit() else -1)
    settled = {str(key) for key, rec in (bench or {}).items()
               if isinstance(rec, dict) and rec.get("status") in ("scored", "unscored")}
    not_scored = {}
    for rec in merged_learning_records(records):
        key = _learning_pr_key(rec)
        number = key[len(PR_KEY_PREFIX):] if str(key).startswith(PR_KEY_PREFIX) else None
        target = scorable_target(rec)
        if target and number and number.isdigit() and number not in settled:
            not_scored.setdefault(int(number), target)
    return {"scored": scored, "not_scored": sorted(not_scored), "not_scored_targets": dict(sorted(not_scored.items()))}


def _unscored_labels(metrics):
    return [f"#{number} {metrics['not_scored_targets'][number]}" for number in metrics["not_scored"]]


def render_benchmarks(metrics):
    scored = [f"#{entry['pr']} {entry['target']} {entry['before']:g} -> {entry['after']:g} ({_signed(entry['delta'])})"
              + (" DROP" if entry["dropped"] else "") for entry in metrics["scored"]]
    line = f"benchmarks: {len(scored)} scored"
    if scored:
        line += f" ({_capped(scored)})"
    pending = _unscored_labels(metrics)
    return line + f", {len(pending)} merged not yet scored" + (f" ({_capped(pending)})" if pending else "")


CHANGE_REVERT = "claude-code-shared/scripts/attribution/change-revert.sh"


def commit_drops(commits, records=()):
    """Flagged commit records (dropped true, scored before/after) as [{commit, target, before, after, delta, revert}].

    revert is a command string only: change-revert.sh <change_id> when a change record has merged_sha == commit, else
    `git revert --no-edit <commit>`. Nothing here runs it.

    A drop whose change record is in reverted_change_ids is skipped, so the line stops once the user reverts. Commit
    records are keyed by the apply sha, change records by merged_sha: only a direct commit on main (apply sha ==
    merged_sha) maps to a change record, so only those get change-revert.sh and the reverted skip. A squash or merge-PR
    apply sha has no change record to match and falls back to `git revert --no-edit <commit>`."""
    reverted = reverted_change_ids(records or ())
    by_sha = {rec.get("merged_sha"): rec.get("change_id") for rec in records or () if isinstance(rec, dict)}
    out = []
    for sha, rec in sorted((commits or {}).items()):
        if not (isinstance(rec, dict) and rec.get("dropped") and rec.get("status") == "scored"):
            continue
        change_id = by_sha.get(sha)
        if change_id and str(change_id) in reverted:
            continue
        command = shlex.join([CHANGE_REVERT, str(change_id)]) if change_id else shlex.join(
            ["git", "revert", "--no-edit", str(sha)])
        out.append({"commit": sha, "target": rec.get("target"), "before": rec.get("before"), "after": rec.get("after"),
                    "delta": rec.get("delta"), "revert": command})
    return out


def render_drops(drops):
    """Drop text for the digest and session line; "" when no commit is flagged. Revert commands are shown, never run."""
    return "; ".join(
        f"SCORE DROP {drop['target']} {drop['before']:g} -> {drop['after']:g} ({_signed(drop['delta'])}) "
        f"at {str(drop['commit'])[:config.SHORT_SHA_WIDTH]}: "
        f"revert with `{drop['revert']}` (run it yourself; nothing reverts automatically)" for drop in drops)


def eligible_no_eval_line(state, shared_root=None):
    """Skills recorded eligible (eval_eligibility's one-way state file) with no eval.json yet, each with its next step
    from eval_onboard.next_step (saved stage files only: no model, no subprocess), or "". Local files only."""
    elig = load_module("lane_status_eligibility", HERE / "eval_eligibility.py")
    skills = [s for s in elig.load_state(state / config.EVAL_ELIGIBILITY_FILE)
              if config.load_benchmark_doc(s, shared_root) is None]
    if not skills:
        return ""
    onboard = load_module("lane_status_onboard", HERE / "eval_onboard.py")
    try:
        rows = elig.load_rows(config.UNIFIED)
    except OSError:
        rows = None
    steps = [f"{s}: {onboard.next_step(s, shared_root, rows=rows)['summary']}" for s in skills]
    return (f"skill evals: {len(skills)} skill(s) eligible, no eval yet ({_capped(steps)}). "
            f"Run /improve-skill-benchmarks <skill> for its next step")


def compaction_line(state):
    """Pending suite-compaction proposals awaiting y/n, or ""."""
    compaction = load_module("lane_status_compaction", HERE / "suite_compaction.py")
    pending = compaction.pending_proposals(state / config.COMPACTION_PROPOSALS_FILE)
    if not pending:
        return ""
    labels = [f"{p['id']} ({p.get('skill')})" for p in pending]
    return (f"compaction: {len(labels)} proposal(s) pending ({_capped(labels)}). "
            f"Answer y or n for each (suite_compaction.resolve)")


def session_line(repo, state=None):
    """The session-start nudge: one line while a merged learning PR into a scorable skill has no score, else "".

    Reads only local state: the benchmark state file in the state dir and the repo's change records. No network, no
    model, never scores anything. Raises on unreadable input; the CLI turns that into silence."""
    state = Path(state) if state else tick_record.state_dir()
    lane_benchmark = load_module("lane_status_benchmark", HERE / "lane_benchmark.py")
    records = load_change_records(repo, learnings_only=True)
    metrics = benchmark_metrics(lane_benchmark.load_records(state / config.BENCHMARK_FILE), records)
    drops = render_drops(commit_drops(lane_benchmark.load_commit_records(state / config.BENCHMARK_FILE), records))
    parts = [drops] if drops else []
    if metrics["not_scored"]:
        labels = _unscored_labels(metrics)
        parts.append(f"benchmarks: {len(labels)} merged learning PR(s) into a scorable skill not yet scored ({_capped(labels)}). "
                     f"Score each yourself: lane_benchmark.py score <PR number> (never runs on its own)")
    parts += [p for p in (eligible_no_eval_line(state), compaction_line(state)) if p]
    return " | ".join(parts)


def skill_word_counts(skills_dir):
    """{skill dir name: words in its SKILL.md}; a skill whose file cannot be read is left out."""
    out = {}
    for path in sorted(Path(skills_dir).glob("*/SKILL.md")):
        try:
            out[path.parent.name] = len(path.read_text().split())
        except (OSError, UnicodeDecodeError):
            continue
    return out


def skill_growth(words, path, now=None):
    """Store this run's word counts and report the delta against the previous run's value.

    path: the growth file (config.SKILL_GROWTH_FILE in the state dir): {"runs": [{"ts", "words": {skill: n}}]}, newest
    config.SKILL_GROWTH_RUNS_CAP runs. Returns {first_run, total, total_delta, deltas: {skill: delta or None for a skill
    with no earlier value}, written}; written is False when the file could not be written (the deltas still stand)."""
    data = config.read_json(path)
    runs = [run for run in (data.get("runs") if isinstance(data, dict) else None) or []
            if isinstance(run, dict) and isinstance(run.get("words"), dict)]
    prev = runs[-1]["words"] if runs else None
    deltas = {skill: (count - prev[skill] if prev is not None and skill in prev else None) for skill, count in sorted(words.items())}
    total = sum(words.values())
    result = {"first_run": prev is None, "total": total,
              "total_delta": None if prev is None else total - sum(prev.values()), "deltas": deltas, "written": True}
    runs.append({"ts": now or tick_record.now_ts(), "words": dict(words)})
    try:
        config.write_private_atomic(path, json.dumps({"runs": runs[-config.SKILL_GROWTH_RUNS_CAP:]}, indent=1) + "\n")
    except OSError:
        result["written"] = False
    return result


def render_growth(metrics):
    line = f"skill growth: {metrics['total']} words in {len(metrics['deltas'])} skills"
    unstored = "" if metrics["written"] else "; not stored (state dir not writable)"
    if metrics["first_run"]:
        return line + " (first run recorded, no previous value)" + unstored
    changed = [f"{skill} {_signed(delta)}" for skill, delta in metrics["deltas"].items() if delta]
    new = [skill for skill, delta in metrics["deltas"].items() if delta is None]
    line += f" ({_signed(metrics['total_delta'])} vs previous run)"
    if changed:
        line += f"; changed: {_capped(changed)}"
    if new:
        line += f"; new: {_capped(new)}"
    return line + unstored


def load_change_records(repo, learnings_only=False):
    """Every readable chg-*.json under <repo>/attribution/change-records; [] when the folder is missing.

    learnings_only: skip, before json.loads, any file whose text lacks the quoted learnings lane marker. Callers that
    only read learning-lane records (the session-start nudge) use it; others need every record (revert refs)."""
    out = []
    marker = f'"{LEARNINGS_LANE}"'
    folder = Path(repo) / change_records_path().relative_to(SHARED_ROOT.parent)
    for path in sorted(folder.glob("chg-*.json")):
        try:
            text = path.read_text()
            if learnings_only and marker not in text:
                continue
            rec = json.loads(text)
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def render_counts(line):
    """The counts-only metrics text: applied, verified and recurred, nothing else."""
    return f"metrics: applied {line['applied']}, verified {line['verified']}, recurred {line['recurred']}"


def metrics_line(repo, learnings_dir=None, state=None, now=None):
    """The one digest line, counts only: "metrics: applied N, verified N, recurred N".

    applied = rows with status applied and no merged_sha; verified = status applied with a merged_sha; recurred = rows
    carrying recurrence_of. No trends, PR counts, benchmark numbers, growth or drop text (session_line keeps the drops).
    Raises when the learnings log is unreadable; the CLI turns that into a warning and exit 1."""
    learnings_dir = Path(learnings_dir or os.environ.get("LOG_LEARNING_DEST") or config.UNIFIED.parent)
    return render_counts(learning_counts.load(learnings_dir)["line"])


def append_metrics_line(repo, learnings_dir=None, state=None, now=None):
    """Build the metrics line and append it to the digest log. Returns the line; raises OSError when the log is unwritable."""
    state = Path(state) if state else tick_record.state_dir()
    line = metrics_line(repo, learnings_dir=learnings_dir, state=state, now=now)
    tick_record.append_digest(state / config.DIGEST_LOG_FILE, [line], now=now)
    return line


def _toplevel():
    return subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip() or "."


def _touch_stamp(path):
    """Mark "nothing to report" for the hook's shell short-circuit. Best effort; never creates the state dir."""
    path = Path(path)
    try:
        if path.parent.is_dir():
            path.touch()
    except OSError:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--metrics-line", action="store_true",
                    help="append the metrics line to the digest log (the post-merge hook's call) and print it")
    ap.add_argument("--session-line", action="store_true",
                    help="print the benchmark reminder for session start (nothing when none, or on any error)")
    ap.add_argument("--quiet-stamp", default=None,
                    help="with --session-line: touch this file when the run was clean and had nothing to report "
                         "(the hook skips Python while it is newer than every input)")
    ap.add_argument("--repo", default=None, help="main checkout (default: git toplevel of cwd)")
    ap.add_argument("--learnings-dir", default=None, help="dir holding unified-learnings.jsonl (default: LOG_LEARNING_DEST, else the repo's)")
    args = ap.parse_args(argv or [])
    if args.session_line:
        try:
            line = session_line(args.repo or _toplevel())
            if line:
                print(line)
            elif args.quiet_stamp:
                _touch_stamp(args.quiet_stamp)
        except Exception:  # noqa: BLE001 - a session-start hook stays silent whatever goes wrong
            pass
        return 0
    if args.metrics_line:
        try:
            print(append_metrics_line(args.repo or _toplevel(), learnings_dir=args.learnings_dir))
        except Exception as error:  # noqa: BLE001
            print(f"warning: metrics line not written: {config.safe_error(str(error))}", file=sys.stderr)
            return 1
        return 0
    print(exit_bar.render_line())
    print(f"digest log: {tick_record.state_dir() / config.DIGEST_LOG_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
