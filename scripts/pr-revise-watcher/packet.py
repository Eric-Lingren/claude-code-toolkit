#!/usr/bin/env python3
"""Validate a pr-revise packet against the harvest, then mark its comments processed.

  packet.py validate <packet.json> --collect <collect.json>

Checks, in order: schema (contracts/pr-revise-packet-schema.json), exactly-once coverage
of the harvested comment IDs in collect.json (items[].id), evidence on every record, and
that every Fix meets all five conditions (code_confirms_comment, on_changed_line,
fits_scope, pr_did_not_drop_or_defer, small_no_design_choice all true) or is the user's
own instruction comment (user_instruction true and security_sensitive not true).

Pass: ledger.mark_processed(ids) runs, exit 0. Fail: a failure alert is raised, nothing
is marked processed, exit 1. A bad packet never becomes a review. Exit 2: bad arguments.
"""
import argparse
import json
import os
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "watcher-core"))
import ledger  # noqa: E402

SCHEMA = os.path.join(HERE, "..", "..", "contracts", "pr-revise-packet-schema.json")
FIVE = ("code_confirms_comment", "on_changed_line", "fits_scope",
        "pr_did_not_drop_or_defer", "small_no_design_choice")


def validate(packet, collect, schema_path=SCHEMA):
    """Return a list of error strings; empty means the packet is valid."""
    import jsonschema
    with open(schema_path) as fh:
        schema = json.load(fh)
    errors = [f"schema: {'/'.join(map(str, e.path)) or '<root>'}: {e.message}"
              for e in jsonschema.Draft7Validator(schema).iter_errors(packet)]
    if errors:
        return errors
    records = packet["records"]
    seen = Counter(r["comment_id"] for r in records)
    harvested = [i["id"] for i in collect.get("items", [])]
    for cid in harvested:
        if seen[cid] == 0:
            errors.append(f"coverage: comment {cid} has no record")
    for cid, n in seen.items():
        if n > 1:
            errors.append(f"coverage: comment {cid} appears {n} times")
        if cid not in harvested:
            errors.append(f"coverage: comment {cid} was not harvested")
    for r in records:
        if not [e for e in r["evidence"] if e.strip()]:
            errors.append(f"evidence: comment {r['comment_id']} has no evidence")
        if r["pile"] != "fix":
            continue
        facts = r["facts"]
        user_ok = facts.get("user_instruction") is True and facts.get("security_sensitive") is not True
        failed = [k for k in FIVE if facts.get(k) is not True]
        if failed and not user_ok:
            errors.append(f"fix: comment {r['comment_id']} fails {', '.join(failed)} "
                          "and is not a user instruction")
    return errors


def default_alerts(title, message):
    """Failure alert through the shared core alert kit."""
    import alert_kit
    import alerts
    spec = alerts.SPEC
    alert_kit.banner(spec, title, message, alert_kit.find_workspace(spec))


def process(packet, collect, alerts=default_alerts, mark=None, schema_path=SCHEMA):
    """Validate; on pass mark every packet comment processed, on fail alert and mark nothing."""
    mark = mark or ledger.mark_processed
    errors = validate(packet, collect, schema_path)
    if errors:
        pr = packet.get("pr", "?") if isinstance(packet, dict) else "?"
        try:
            alerts("pr-revise packet failed validation",
                   f"{pr}: {len(errors)} error(s). {errors[0]}")
        except Exception:
            pass  # a dead alert channel must not turn a failure into a pass
        return errors
    mark([r["comment_id"] for r in packet["records"]])
    return []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate")
    v.add_argument("packet")
    v.add_argument("--collect", required=True)
    args = ap.parse_args(argv)
    try:
        with open(args.packet) as fh:
            packet = json.load(fh)
        with open(args.collect) as fh:
            collect = json.load(fh)
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    try:
        errors = process(packet, collect)
    except KeyError as exc:
        sys.stderr.write(f"error: {exc.args[0]}\n")
        return 1
    for e in errors:
        sys.stderr.write(e + "\n")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
