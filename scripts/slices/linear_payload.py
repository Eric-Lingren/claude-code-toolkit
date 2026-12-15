#!/usr/bin/env python3
"""Map a validated slice-ticket request to Linear MCP save_issue arguments.

  linear_payload.py --request FILE --team TEAM            (create)
  linear_payload.py --request FILE --description FILE     (stamp: current description)

create -> {"team", "title", "description", "parentId", "blockedBy"}, never "id".
stamp  -> {"id", "description"}, never "team"; description is the current
          description with the stamp line replaced or appended (stamp_line.py).
find_by_title has no save_issue payload and exits non-zero.
The request is checked against slice-ticket-request-schema first; an invalid
request exits non-zero and prints no payload. No network.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from stamp_line import apply_line  # noqa: E402

SHARED = os.path.dirname(os.path.dirname(HERE))
VALIDATE = os.path.join(SHARED, "scripts", "shared", "validate-schema.sh")
REQ_SCHEMA = os.path.join(SHARED, "contracts", "slice-ticket-request-schema.json")


def validate_request(path: str) -> str | None:
    r = subprocess.run(["bash", VALIDATE, "--instance", REQ_SCHEMA, path],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return (r.stderr or r.stdout).strip() or "request failed schema validation"
    return None


def build_payload(req: dict, team: str | None = None, description: str | None = None) -> dict:
    op = req["op"]
    if op == "create":
        if not team:
            raise ValueError("create needs --team")
        return {"team": team, "title": req["title"], "description": req["body"],
                "parentId": req["parent"], "blockedBy": list(req["blocked_by"])}
    if op == "stamp":
        if description is None:
            raise ValueError("stamp needs --description (current description)")
        return {"id": req["ticket_id"], "description": apply_line(description, req["line"])}
    raise ValueError(f"op {op} has no save_issue payload")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--request", required=True)
    p.add_argument("--team")
    p.add_argument("--description", help="file holding the current ticket description (stamp)")
    a = p.parse_args(argv)
    err = validate_request(a.request)
    if err:
        print(f"ERROR: invalid request: {err}", file=sys.stderr)
        return 1
    with open(a.request, encoding="utf-8") as fh:
        req = json.load(fh)
    desc = None
    if a.description:
        with open(a.description, encoding="utf-8") as fh:
            desc = fh.read()
    try:
        payload = build_payload(req, a.team, desc)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
