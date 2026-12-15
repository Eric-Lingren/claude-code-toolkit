#!/usr/bin/env python3
"""Read a headless `claude -p --output-format json` result file.

  parse-claude-result.py RESULT_JSON

Prints the session id on line 1 (empty when absent or the file is unreadable), then one
line per permission denial: the tool name, plus "(command)" for a Bash command.
Never fails: a missing or malformed result reads as no session and no denials.
"""
import json
import sys


def parse(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    lines = [d.get("session_id") or ""]
    for x in d.get("permission_denials") or []:
        name = x.get("tool_name") or x.get("tool") or "unknown"
        detail = x.get("tool_input") or {}
        cmd = detail.get("command") if isinstance(detail, dict) else None
        lines.append(name + (f"({cmd})" if cmd else ""))
    return lines


if __name__ == "__main__":
    print("\n".join(parse(sys.argv[1])))
