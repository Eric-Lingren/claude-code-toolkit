#!/usr/bin/env python3
"""Deterministic reply-quality check for pr-revise-watcher draft replies.

Enforces the checkable rules from skills/pr-revise/SKILL.md "8b. Reply-body quality bar":
no commit SHA, no reviewer handle, no "as an AI"/drafting meta-commentary, no hedging, no
restating the reviewer's comment, and (fix pile) no claim that unwritten work is done.
Judgement rules (match register, cite real paths) stay with the agent prompt.

  check(body, author=None, pile=None, comment_body=None, stale=False) -> [{"rule", "detail"}]
  A stale draft (stale=True) is always refused.
  promises_work(body) -> True when the reply says a change is coming. Such a reply only posts with
  a fix commit to link, which review_session.py enforces.
CLI: reply_check.py < request.json   with {"body", "author", "pile", "comment_body"}; exit 1 on violations.
"""
import json
import re
import sys

SHA = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b", re.I)
META = re.compile(r"\bas an ai\b|\bi'?m an ai\b|\blanguage model\b|\bdrafting\b|\bdraft reply\b|\bhere'?s a (draft|reply)\b", re.I)
HEDGE = re.compile(r"\b(perhaps|it seems|it appears|i think maybe|maybe|possibly|i guess|arguably)\b", re.I)
DONE = re.compile(r"\b(fixed|done|changed|pushed|committed|resolved|addressed)\b", re.I)
# "I'll leave it" and "I'll keep it" are pushback, not a promise.
PROMISE = re.compile(r"\b(?:i|we)(?:['’]ll| will) (?!leave\b|keep\b|stick\b|hold\b)"
                     r"|\bfixing\b|\bgoing to\b"
                     r"|\bwill (?:do|fix|remove|update|change|add|rename|move|drop|address)\b", re.I)
MIN_RESTATE = 30


def check(body, author=None, pile=None, comment_body=None, stale=False):
    v = []

    def add(rule, detail):
        v.append({"rule": rule, "detail": detail})

    if stale:
        add("stale-draft", "draft predates the fix being demoted to Ask and may claim work that was not done; redraft or edit it")
        return v
    if not body or not body.strip():
        add("empty", "reply body is empty")
        return v
    if author and re.search(r"(?<![\w-])@?" + re.escape(author) + r"(?![\w-])", body, re.I):
        add("reviewer-handle", f"body mentions reviewer handle {author!r}")
    match = SHA.search(body)
    if match:
        add("commit-sha", f"body contains a commit SHA {match.group(0)!r}; relay stitches it in")
    match = META.search(body)
    if match:
        add("meta", f"meta-commentary {match.group(0)!r}")
    match = HEDGE.search(body)
    if match:
        add("hedging", f"hedging word {match.group(0)!r}")
    if comment_body and len(comment_body.strip()) >= MIN_RESTATE and comment_body.strip().lower() in body.lower():
        add("restates-comment", "body repeats the reviewer's comment back at them")
    if pile == "fix":
        match = DONE.search(body)
        if match:
            add("claims-done", f"{match.group(0)!r} claims unwritten work is done; write 'fixing by ...'")
    return v


def promises_work(body):
    return bool(PROMISE.search(body or ""))


if __name__ == "__main__":
    req = json.load(sys.stdin)
    out = check(req.get("body"), req.get("author"), req.get("pile"), req.get("comment_body"), req.get("stale", False))
    print(json.dumps(out))
    sys.exit(1 if out else 0)
