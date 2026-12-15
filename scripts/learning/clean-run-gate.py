#!/usr/bin/env python3
"""clean-run-gate.py — decide from the transcript whether a run has any correction signal.

Prints "clean" when the session JSONL shows no signal, else "signals: <reasons>".
Fails open: a missing or unreadable transcript prints "signals: no-transcript",
so the caller still spawns capture-learning.

Signals:
  tool_error    a tool_result block with is_error true
  user_correction  a plain user text turn matching a correction phrase

Usage: clean-run-gate.py --transcript PATH
Exit code is always 0.
"""
import argparse
import json
import re
import sys

CORRECTION = re.compile(
    r"\b(no[,.! ]|nope|don'?t|do not|stop|wrong|instead|not what|that'?s not|"
    r"actually|why did you|you (missed|forgot|should have)|revert|undo)\b",
    re.IGNORECASE,
)


def signals(path):
    found = set()
    try:
        fh = open(path, encoding="utf-8")
    except (OSError, TypeError):
        return {"no-transcript"}
    with fh:
        for line in fh:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("type") != "user":
                continue
            msg = entry.get("message")
            content = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            if not isinstance(content, list):
                continue
            for block in content:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_result" and block.get("is_error"):
                    found.add("tool_error")
                elif block.get("type") == "text" and not entry.get("isMeta"):
                    text = block.get("text", "")
                    if not text.startswith("<") and CORRECTION.search(text):
                        found.add("user_correction")
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--transcript", required=True)
    args = ap.parse_args()
    found = signals(None if args.transcript == "null" else args.transcript)
    print("clean" if not found else "signals: " + ",".join(sorted(found)))


if __name__ == "__main__":
    sys.exit(main())
