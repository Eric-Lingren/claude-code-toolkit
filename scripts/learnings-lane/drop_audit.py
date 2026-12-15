#!/usr/bin/env python3
# drop_audit.py: audit the lane's drops, measure how many dropped learnings were dropped wrongly
# What: samples dropped learnings (status stale or invalid, the rows the interactive /improve-skill-learnings run drops), shows each drop reason next to the learning text, and
#   computes the false-drop rate from a results file of human or reviewer labels (overall and per drop reason). The sample is deterministic for a given seed.
# When: by hand, to check whether a validator rule (e.g. contradicts_shared_resource) throws away good learnings; label sampled rows in the results file, rerun
# Results file (JSON): {"labels": [{"id": FULL_ID, "label": "false_drop" | "correct_drop", "labeler": WHO, "note": WHY}]}; an id may be a unique prefix.
#   Unlabeled drops are not counted in any rate.
# Usage: drop_audit.py [--learnings PATH] [--results PATH] [--sample N] [--seed S] [--reason R] [--out claude-code-shared/learnings/lane-drop-audit.md]
# Exit: 0 report written, no reason over the high-rate threshold; 2 some reason has a false-drop rate at or above HIGH_RATE (the rule needs a look)
import argparse
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))
config = load_module("lane_config", HERE / "config.py")
REPO = HERE.parent.parent.parent

DROPPED_STATUSES = ("stale", "invalid")
LABEL_FALSE = "false_drop"
LABEL_CORRECT = "correct_drop"
LABELS = (LABEL_FALSE, LABEL_CORRECT)
NO_REASON = "(none recorded)"
HIGH_RATE = 0.2
DEFAULT_SAMPLE = 10
DEFAULT_SEED = 1
DEFAULT_LEARNINGS = REPO / "claude-code-shared" / "learnings" / "unified-learnings.jsonl"
DEFAULT_RESULTS = REPO / "claude-code-shared" / "learnings" / "lane-drop-audit-results.json"
DEFAULT_OUT = REPO / "claude-code-shared" / "learnings" / "lane-drop-audit.md"
TEXT_CAP = 200


def load_rows(path):
    """Learning rows from a jsonl file. Blank and unparseable lines are skipped."""
    return config.read_jsonl(path, dicts_only=True)


def drop_reason(row):
    return row.get("reason") or NO_REASON


def dropped(rows, reason=None):
    """Rows whose status is stale or invalid, sorted by id so order never depends on file order. reason filters on the
    recorded drop reason (NO_REASON matches rows with none)."""
    out = [row for row in rows if row.get("status") in DROPPED_STATUSES and row.get("id")]
    if reason is not None:
        out = [row for row in out if drop_reason(row) == reason]
    return sorted(out, key=lambda row: str(row["id"]))


def sample_dropped(rows, n, seed=DEFAULT_SEED, reason=None):
    """Up to n dropped rows, picked with random.Random(seed) from the id-sorted dropped list: same rows and seed, same sample."""
    pool = dropped(rows, reason)
    if n >= len(pool):
        return pool
    return sorted(random.Random(seed).sample(pool, max(n, 0)), key=lambda row: str(row["id"]))


def load_labels(path):
    """[{id, label, ...}] from the results file; a missing file is no labels. Bad labels raise ValueError."""
    p = Path(path)
    if not p.exists():
        return []
    labels = json.loads(p.read_text()).get("labels", [])
    for entry in labels:
        if entry.get("label") not in LABELS:
            raise ValueError(f"label for {entry.get('id')!r} must be one of {LABELS}, got {entry.get('label')!r}")
    return labels


def entry_targets(entry, pool):
    """Dropped rows a label entry names: the exact id match alone when one exists, else every row whose id starts with the
    entry id. A falsy entry id names nothing. A non-exact prefix naming more than one row raises ValueError."""
    eid = entry.get("id")
    if not eid:
        return []
    eid = str(eid)
    exact = [row for row in pool if str(row["id"]) == eid]
    if exact:
        return exact
    hits = [row for row in pool if str(row["id"]).startswith(eid)]
    if len(hits) > 1:
        raise ValueError(f"ambiguous label prefix {eid!r} matches {len(hits)} dropped rows; use a longer id")
    return hits


def label_for(row, labels, pool=None):
    """The label entry for a row: exact id match, else a unique-prefix match. None when unlabeled.
    pool is the dropped rows used to check prefix uniqueness (default: just this row).
    Two entries labeling the same row differently raise ValueError; so does a prefix that matches several pool rows."""
    rid = str(row["id"])
    pool = [row] if pool is None else pool
    hits = [entry for entry in labels if entry.get("id") and str(entry["id"]) == rid] or \
           [entry for entry in labels if any(str(target["id"]) == rid for target in entry_targets(entry, pool))]
    if len({entry["label"] for entry in hits}) > 1:
        raise ValueError(f"conflicting labels for {rid}")
    return hits[0] if hits else None


def _rate(false, labeled):
    return false / labeled if labeled else None


def false_drop_rate(rows, labels):
    """False-drop rate over labeled dropped rows: false_drop / (false_drop + correct_drop).
    Returns {"dropped", "labeled", "false", "rate", "by_reason": {reason: {"dropped", "labeled", "false", "rate"}}}.
    rate is None when nothing is labeled. A label whose id matches no dropped row is counted in "orphans"."""
    pool = dropped(rows)
    by = {}
    for row in pool:
        bucket = by.setdefault(drop_reason(row), {"dropped": 0, "labeled": 0, "false": 0})
        bucket["dropped"] += 1
        entry = label_for(row, labels, pool)
        if entry:
            bucket["labeled"] += 1
            bucket["false"] += entry["label"] == LABEL_FALSE
    for bucket in by.values():
        bucket["rate"] = _rate(bucket["false"], bucket["labeled"])
    labeled = sum(bucket["labeled"] for bucket in by.values())
    false = sum(bucket["false"] for bucket in by.values())
    matched = sum(1 for entry in labels if entry_targets(entry, pool))
    return {"dropped": len(pool), "labeled": labeled, "false": false, "rate": _rate(false, labeled),
            "by_reason": dict(sorted(by.items())), "orphans": len(labels) - matched}


def high_reasons(result, threshold=HIGH_RATE):
    """Drop reasons whose false-drop rate is at or above threshold (needs at least one label)."""
    return [reason for reason, bucket in result["by_reason"].items() if bucket["rate"] is not None and bucket["rate"] >= threshold]


def _pct(rate):
    return "n/a" if rate is None else f"{rate * 100:.0f}%"


def _cell(text):
    text = " ".join(str(text or "").split())
    text = text if len(text) <= TEXT_CAP else text[:TEXT_CAP - 3] + "..."
    return text.replace("|", "\\|")


def render_report(rows, labels, sample, result, seed=DEFAULT_SEED, threshold=HIGH_RATE):
    """Markdown report: conclusion, rates per reason, then the sample (drop reason beside the learning text)."""
    high = high_reasons(result, threshold)
    lines = ["# Lane drop audit", "",
             f"## Conclusion: {'HIGH false-drop rate: ' + ', '.join(high) if high else 'no change needed'}", ""]
    lines += [f"False-drop rate: {result['false']} of {result['labeled']} labeled drops ({_pct(result['rate'])}); "
              f"{result['dropped']} learnings dropped in total. High means at least {_pct(threshold)} of labeled "
              f"drops for a reason were wrong. Unlabeled drops are not counted.", ""]
    lines += ["| Drop reason | Dropped | Labeled | False drops | False-drop rate |", "|---|---|---|---|---|"]
    lines += [f"| {_cell(reason)} | {bucket['dropped']} | {bucket['labeled']} | {bucket['false']} | {_pct(bucket['rate'])} |"
              for reason, bucket in result["by_reason"].items()]
    lines += [""]
    if result["orphans"]:
        lines += [f"Warning: {result['orphans']} label(s) match no dropped learning.", ""]
    lines += [f"## Sample (seed {seed}, {len(sample)} of {result['dropped']} drops)", "",
              "| Id | Status | Drop reason | Label | Problem | Fix |", "|---|---|---|---|---|---|"]
    pool_rows = dropped(rows)
    for row in sample:
        entry = label_for(row, labels, pool_rows)
        lines.append(f"| `{str(row['id'])[:8]}` | {row.get('status')} | {_cell(drop_reason(row))} | "
                     f"{entry['label'] if entry else 'unlabeled'} | {_cell(row.get('problem'))} | {_cell(row.get('fix'))} |")
    confirmed = [(row, label_for(row, labels, pool_rows)) for row in pool_rows]
    confirmed = [(row, entry) for row, entry in confirmed if entry and entry["label"] == LABEL_FALSE]
    if confirmed:
        lines += ["", "## Confirmed false drops", ""]
        lines += [f"- `{str(row['id'])[:8]}` ({drop_reason(row)}), {entry.get('labeler', 'unknown')}: {_cell(entry.get('note'))}"
                  for row, entry in confirmed]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Sample dropped learnings and measure the false-drop rate.")
    ap.add_argument("--learnings", default=str(DEFAULT_LEARNINGS))
    ap.add_argument("--results", default=str(DEFAULT_RESULTS))
    ap.add_argument("--sample", type=int, default=DEFAULT_SAMPLE)
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--reason", default=None, help="only sample drops with this reason")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    args = ap.parse_args(argv)
    rows = load_rows(args.learnings)
    try:
        labels = load_labels(args.results)
        result = false_drop_rate(rows, labels)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    sample = sample_dropped(rows, args.sample, args.seed, args.reason)
    report = render_report(rows, labels, sample, result, args.seed)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report)
    print(report)
    return 2 if high_reasons(result) else 0


if __name__ == "__main__":
    sys.exit(main())
