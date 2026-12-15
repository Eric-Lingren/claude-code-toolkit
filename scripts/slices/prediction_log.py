#!/usr/bin/env python3
"""prediction_log.py - append one prediction record per ticketed slice.

Usage:
    prediction_log.py append --slices-file PATH [--log PATH]

For every slice in the slices file that has a ticket_url, appends one JSON
line to claude-code-shared/learnings/slice-predictions.jsonl (override with
--log; tests must). Slices without a ticket_url are skipped. Appends happen
under fcntl.flock, never rewriting earlier lines. The log lives outside
docs/, so clean-scaffolding never removes it. It holds ticket URLs, so it is
gitignored. Every run appends a row for every ticketed slice, so re-running the
ticket stage repeats rows with a newer timestamp.

Record: ticket, slice, predicted_score, band, flags, est_code_lines, seed,
parent_ticket, sibling_tickets, timestamp.
"""
import argparse
import fcntl
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ticket_ids import ticket_id  # noqa: E402

DEFAULT_LOG = (Path(__file__).resolve().parents[2]
               / "learnings" / "slice-predictions.jsonl")


def slice_ticket(url):
    """Ticket id for a log row, falling back to the last URL segment."""
    return ticket_id(url, url.rstrip("/").rsplit("/", 1)[-1] or url)


def build_records(data, now):
    parent = (data.get("parent_ticket") or {}).get("id")
    ticketed = [item for item in data["slices"] if item.get("ticket_url")]
    ids = {item["id"]: slice_ticket(item["ticket_url"]) for item in ticketed}
    out = []
    for item in ticketed:
        mine = ids[item["id"]]
        out.append({
            "ticket": mine,
            "slice": item["id"],
            "ticket_url": item["ticket_url"],
            "predicted_score": item["score"]["complexity"],
            "band": item["band"],
            "flags": [flag["name"] for flag in item.get("flags", [])],
            "est_code_lines": item["est_code_lines"],
            "seed": data["source_seed"],
            "parent_ticket": parent,
            "sibling_tickets": [other for other in ids.values() if other != mine],
            "timestamp": now,
        })
    return out


def append(slices_file, log):
    data = json.loads(Path(slices_file).read_text())
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    records = build_records(data, now)
    if not records:
        return 0
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(json.dumps(record) + "\n" for record in records)
    with open(log, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            handle.write(payload)
            handle.flush()
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    return len(records)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="cmd", required=True)
    append_cmd = commands.add_parser("append")
    append_cmd.add_argument("--slices-file", required=True)
    append_cmd.add_argument("--log", default=str(DEFAULT_LOG))
    args = parser.parse_args(argv)
    try:
        count = append(args.slices_file, args.log)
    except (OSError, ValueError, KeyError) as err:
        print(f"prediction_log: {err}", file=sys.stderr)
        return 1
    print(f"appended {count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
