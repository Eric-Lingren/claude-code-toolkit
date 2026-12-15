#!/usr/bin/env python3
"""ledger_checks.py: deterministic quote and span checks shared by the learnings-lane modules.

What: pure functions that each return {"ok": bool, "reason": str, ...extra}. A model never types a location or
  decides a quote is present; these checks do.
  quote_in_text(quote, text)                 verbatim span present (CRLF normalized, whitespace otherwise exact)
  quotes_cover_source(quotes, source)        every word of source is inside a quote or is a connector word
  quote_at_sha(quote, path, sha, repo)       quote present in the file as of a git sha
  old_text_matches_once(old_text, text)      old_text occurs exactly once (overlaps counted)
  Empty or whitespace-only quotes always fail.
CLI: ledger_checks.py <check> [args]; prints the result JSON to stdout. On failure prints the reason to stderr and
  exits 1; bad usage exits 2. Subcommands: quote-in-text, quotes-cover-source, quote-at-sha, old-text-matches-once.
  Text comes from --file/--text, source from --source/--source-file.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

CONNECTORS = frozenset({
    "and", "or", "then", "also", "plus", "but", "so", "to", "the", "a", "an", "as", "well", "with", "while",
    "after", "before", "that", "which", "too", "additionally", "next", "finally", "both", "&",
})


def _res(ok, reason, **extra):
    return {"ok": ok, "reason": reason, **extra}


def _norm(s):
    return s.replace("\r\n", "\n").replace("\r", "\n")


def _count(needle, hay):
    """Occurrences of needle in hay, overlaps counted."""
    n, i = 0, hay.find(needle)
    while i != -1:
        n += 1
        i = hay.find(needle, i + 1)
    return n


def _empty(quote):
    return not quote or not quote.strip()


def quote_in_text(quote, text):
    if _empty(quote):
        return _res(False, "empty quote")
    q, t = _norm(quote), _norm(text)
    c = _count(q, t)
    if c == 0:
        return _res(False, "quote not found in text", count=0)
    return _res(True, "quote found", count=c)


def quotes_cover_source(quotes, source, connectors=CONNECTORS):
    if not quotes:
        return _res(False, "no quotes given")
    src = _norm(source)
    spans = []
    for quote in quotes:
        if _empty(quote):
            return _res(False, "empty quote")
        q = _norm(quote)
        i = src.find(q)
        if i == -1:
            return _res(False, f"quote not found in source: {quote!r}")
        while i != -1:
            spans.append((i, i + len(q)))
            i = src.find(q, i + 1)
    covered = [False] * len(src)
    for a, b in spans:
        for k in range(a, b):
            covered[k] = True
    rest = "".join(ch if not covered[k] else " " for k, ch in enumerate(src))
    words = re.findall(r"[A-Za-z0-9_'’&-]+", rest)
    uncovered = [w for w in words if w.lower().strip("'’-") not in connectors]
    if uncovered:
        return _res(False, "source not covered by quotes, uncovered words: " + " ".join(uncovered), uncovered=uncovered)
    return _res(True, "quotes cover source")


GIT_TIMEOUT = 60

def _git_show(repo, sha, path):
    try:
        proc = subprocess.run(["git", "show", f"{sha}:{path}"], cwd=str(repo) if repo else None,
                           capture_output=True, timeout=GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, f"git show timed out after {GIT_TIMEOUT}s"
    if proc.returncode != 0:
        return None, proc.stderr.decode("utf-8", "replace").strip()
    return proc.stdout.decode("utf-8", "replace"), ""


def quote_at_sha(quote, path, sha, repo=None):
    if _empty(quote):
        return _res(False, "empty quote")
    text, err = _git_show(repo, sha, path)
    if text is None:
        return _res(False, f"cannot read {path} at {sha}: {err}")
    r = quote_in_text(quote, text)
    if not r["ok"]:
        r["reason"] = f"quote not found in {path} at {sha}"
    return r


def old_text_matches_once(old_text, text):
    if not old_text:
        return _res(False, "empty old text")
    c = _count(_norm(old_text), _norm(text))
    if c == 1:
        return _res(True, "old text matches once", count=1)
    return _res(False, f"old text has {c} matches, expected exactly 1", count=c)


def _read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        raise SystemExit_(f"cannot read {path}: {e.strerror}")


class SystemExit_(Exception):
    pass


def _text_arg(a, file_attr="file", text_attr="text"):
    if getattr(a, file_attr, None):
        return _read(getattr(a, file_attr))
    if getattr(a, text_attr, None) is not None:
        return getattr(a, text_attr)
    raise SystemExit_(f"need --{file_attr} or --{text_attr}")


def _parser():
    parser = argparse.ArgumentParser(prog="ledger_checks.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add(name, *flags):
        s = sub.add_parser(name)
        for f in flags:
            s.add_argument(f[0], **f[1])
        return s

    q = ("--quote", {"required": True})
    f = ("--file", {})
    t = ("--text", {})
    add("quote-in-text", q, f, t)
    add("quotes-cover-source", ("--quote", {"action": "append", "required": True}),
        ("--source", {}), ("--source-file", {}))
    add("quote-at-sha", q, ("--path", {"required": True}), ("--sha", {"required": True}), ("--repo", {}))
    add("old-text-matches-once", ("--old", {"required": True}), f, t)
    return parser


def main(argv=None):
    a = _parser().parse_args(argv)
    try:
        if a.cmd == "quote-in-text":
            r = quote_in_text(a.quote, _text_arg(a))
        elif a.cmd == "quotes-cover-source":
            r = quotes_cover_source(a.quote, _text_arg(a, "source_file", "source"))
        elif a.cmd == "quote-at-sha":
            r = quote_at_sha(a.quote, a.path, a.sha, repo=a.repo)
        else:
            r = old_text_matches_once(a.old, _text_arg(a))
    except SystemExit_ as e:
        print(str(e), file=sys.stderr)
        return 1
    print(json.dumps(r))
    if not r["ok"]:
        print(r["reason"], file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
