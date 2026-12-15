#!/usr/bin/env python3
"""scrub_check.py: scan a runs/<skill>/ directory for what must never be committed.

What: finds client names, absolute home paths (/Users/<name>/, /home/<name>/, ~/), ticket ids and code excerpts
  (fenced blocks) in every text file under the directory. Review packets and eval.json are written through
  test_case_builder.sanitize_output by eval_rebuild; this check proves nothing slipped past.
  Ids this lane mints itself (MG-<n> group ids) are not ticket ids.
CLI: scrub_check.py <runs/skill dir> [--names FILE]  (names default to env LANE_SCRUB_NAMES)
  Prints one "file:line: kind: text" per hit. Exit 0 clean, 1 hits found, 2 bad directory.
"""
import argparse
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

test_case_builder = load_module("test_case_builder", HERE / "test_case_builder.py")

HOME_PATH = re.compile(r"/Users/[^/\s\"']+|/home/[^/\s\"']+|(?<![\w.])~/[\w.@+-]")
FENCE_LINE = re.compile(r"```")
TICKET = test_case_builder.TICKET
LANE_PREFIXES = {"MG"}
TEXT_SUFFIXES = {".json", ".txt", ".md", ".log", ".jsonl"}


def scan_text(text, names=()):
    """[(line_number, kind)] for every hit in text."""
    pattern = test_case_builder.name_pattern(names)
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        if pattern and pattern.search(line):
            hits.append((n, "client name"))
        if HOME_PATH.search(line):
            hits.append((n, "home path"))
        if any(m.group(0).split("-")[0] not in LANE_PREFIXES for m in TICKET.finditer(line)):
            hits.append((n, "ticket id"))
        if FENCE_LINE.search(line):
            hits.append((n, "code excerpt"))
    return hits


def scan_dir(runs_dir, names=()):
    """[(path, line, kind, text)] for every hit under runs_dir."""
    out = []
    for path in sorted(Path(runs_dir).rglob("*")):
        if not path.is_file() or path.suffix not in TEXT_SUFFIXES:
            continue
        try:
            text = path.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        lines = text.splitlines()
        for n, kind in scan_text(text, names):
            out.append((path, n, kind, lines[n - 1].strip()[:120]))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Scan a runs/<skill>/ directory for client names, home paths, ticket ids and code.")
    ap.add_argument("runs_dir")
    ap.add_argument("--names", default=None, help="file with one client name per line (default: env LANE_SCRUB_NAMES)")
    args = ap.parse_args(argv)
    if not Path(args.runs_dir).is_dir():
        print(f"error: not a directory: {args.runs_dir}", file=sys.stderr)
        return 2
    hits = scan_dir(args.runs_dir, test_case_builder.load_names(args.names))
    for path, n, kind, text in hits:
        print(f"{path}:{n}: {kind}: {text}")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
