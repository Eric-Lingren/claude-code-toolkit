#!/usr/bin/env python3
"""Replay stored fact records through the current rules; no tokens, no model calls.

What: loads contracts/pr-revise-replay-cases.json (facts only, see benchmark.py export-replay),
  runs rules.assign on each case's facts and compares the pile with the stored expected pile. A
  changed outcome is a failure until the user approves it: add {"case_id", "pile"} (the new pile)
  to contracts/pr-revise-replay-approvals.json. An approval only covers that exact new pile.
  An empty snapshot passes.
Usage: replay.py [--cases FILE] [--approvals FILE]   exit 0 pass, 1 unapproved changes.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rules  # noqa: E402

CONTRACTS = os.path.join(HERE, "..", "..", "contracts")
CASES = os.path.join(CONTRACTS, "pr-revise-replay-cases.json")
APPROVALS = os.path.join(CONTRACTS, "pr-revise-replay-approvals.json")


def _load(path, key):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh).get(key) or []


def replay(cases, approvals=(), rules_doc=None):
    """Rows for every case whose pile changed: {case_id, stored, new, rule_id, approved}."""
    rules_doc = rules_doc or rules.load_rules()
    ok = {(a["case_id"], a["pile"]) for a in approvals}
    out = []
    for c in cases:
        res = rules.assign(c["facts"], rules=rules_doc)
        if res["pile"] != c["expected_pile"]:
            out.append({"case_id": c["case_id"], "stored": c["expected_pile"], "new": res["pile"],
                        "rule_id": res["rule_id"], "approved": (c["case_id"], res["pile"]) in ok})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cases", default=CASES)
    ap.add_argument("--approvals", default=APPROVALS)
    args = ap.parse_args(argv)
    cases = _load(args.cases, "cases")
    changed = replay(cases, _load(args.approvals, "approvals") if os.path.exists(args.approvals) else [])
    bad = [c for c in changed if not c["approved"]]
    print(json.dumps({"cases": len(cases), "changed": len(changed), "unapproved": len(bad), "rows": changed}))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
