#!/usr/bin/env python3
"""JSON helpers for tickets-github.sh. Pure local file work, no network.

  result OP STATUS TICKET_ID URL ERROR   print a result JSON (empty string -> null)
  op FILE                                op name of a request, or find_by_title if unreadable
  get FILE KEY                           print one request field (empty for null)
  blockers FILE                          print blocked_by ids, one per line
  match TITLE FILE                       print "<number>\\t<url>" for an exact-title hit in gh issue list JSON
  same-body FILE FILE                      exit 0 when both match, ignoring CRLF and outer blank space
  split-view FILE BODY_OUT               write the gh issue view body to BODY_OUT, print its url
"""
from __future__ import annotations

import json
import sys


def main(argv: list[str]) -> int:
    cmd, args = argv[0], argv[1:]
    if cmd == "result":
        op, status, tid, url, err = args
        print(json.dumps({"op": op, "status": status, "ticket_id": tid or None,
                          "url": url or None, "error": err or None}))
    elif cmd == "op":
        try:
            op = json.load(open(args[0]))["op"]
        except Exception:
            op = ""
        print(op if op in ("find_by_title", "create", "stamp") else "find_by_title")
    elif cmd == "get":
        value = json.load(open(args[0])).get(args[1])
        print("" if value is None else value)
    elif cmd == "blockers":
        print("\n".join(json.load(open(args[0]))["blocked_by"]))
    elif cmd == "match":
        for issue in json.load(open(args[1])):
            if issue.get("title") == args[0]:
                print(f'{issue["number"]}\t{issue["url"]}')
                break
    elif cmd == "same-body":
        texts = []
        for path in args:
            with open(path, encoding="utf-8") as fh:
                texts.append(fh.read().replace("\r\n", "\n").strip())
        return 0 if texts[0] == texts[1] else 1
    elif cmd == "split-view":
        view = json.load(open(args[0]))
        with open(args[1], "w", encoding="utf-8") as fh:
            fh.write(view.get("body") or "")
        print(view.get("url") or "")
    else:
        print(f"unknown command: {cmd}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
