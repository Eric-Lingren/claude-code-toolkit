#!/usr/bin/env python3
"""evidence_pack.py - build the comment evidence pack persona-judge and the adversary read.

Usage: evidence_pack.py --collect collect.json --scope scope.json [--id COMMENT_ID]

The pack for one comment is one JSON object:
  {"comment": {id, body, path, line}, "ticket": {...} | null, "pr_description": str,
   "changed_lines": [{"path", "lines": [new-side line numbers]}]}
`changed_lines` holds only the commented file's entry (empty when the comment has no path or
the file is not in the PR). Prints {"packs": [...]} for every comment, or one pack with --id.
"""
import argparse
import json
import sys


def build(item, scope):
    ticket = scope.get("ticket") or {}
    path = item.get("path")
    changed = [{"path": f["path"], "lines": f.get("lines", [])}
               for f in scope.get("changed_files", []) if path and f.get("path") == path]
    return {"comment": {"id": item["id"], "body": item.get("body", ""), "path": path, "line": item.get("line")},
            "ticket": ticket if ticket.get("found") else None,
            "pr_description": scope.get("body") or "",
            "changed_lines": changed}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--collect", required=True)
    ap.add_argument("--scope", required=True)
    ap.add_argument("--id")
    args = ap.parse_args(argv)
    with open(args.collect, encoding="utf-8") as fh:
        items = json.load(fh).get("items", [])
    with open(args.scope, encoding="utf-8") as fh:
        scope = json.load(fh)
    packs = [build(i, scope) for i in items if args.id is None or i.get("id") == args.id]
    if args.id is not None:
        if not packs:
            print(f"no comment {args.id}", file=sys.stderr)
            return 1
        print(json.dumps(packs[0]))
    else:
        print(json.dumps({"packs": packs}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
