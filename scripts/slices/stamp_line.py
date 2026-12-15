#!/usr/bin/env python3
"""Render and apply the 'Size budget:' and 'Sliced:' ticket lines.

Pure text functions, no network.

  stamp_line.py render size --band yellow --lines 200 --flags a,b
      -> Size budget: yellow, about 200 code lines or fewer, expected flags: a, b
  stamp_line.py render sliced --keys KEY-a KEY-b
      -> Sliced: 2 slices → KEY-a, KEY-b
  stamp_line.py apply --line "<line>" [--file PATH]
      Reads the description from PATH (or stdin), prints it with the line
      replaced (same opening words) or appended when none exists.
"""
from __future__ import annotations

import argparse
import sys


def render_size_budget(band: str, lines: int, flags: list[str] | None = None) -> str:
    listed = ", ".join(flag.strip() for flag in (flags or []) if flag.strip()) or "none"
    return f"Size budget: {band}, about {lines} code lines or fewer, expected flags: {listed}"


def render_sliced(keys: list[str]) -> str:
    count = len(keys)
    noun = "slice" if count == 1 else "slices"
    return f"Sliced: {count} {noun} → {', '.join(keys)}"


def line_prefix(line: str) -> str:
    """Everything up to and including the first colon, or "" when there is none."""
    head, sep, _ = line.partition(":")
    return head + sep if sep else ""


def apply_line(description: str, line: str) -> str:
    """Replace the line sharing `line`'s "Prefix:", or append it.

    Never leaves two lines with the same prefix: the first match is replaced in
    place and any further matches are dropped. A line with no colon only matches
    a row identical to it.
    """
    line = line.strip()
    prefix = line_prefix(line)
    out: list[str] = []
    placed = False
    for row in description.split("\n"):
        if (row.startswith(prefix) if prefix else row == line):
            if not placed:
                out.append(line)
                placed = True
            continue
        out.append(row)
    if placed:
        return "\n".join(out)
    if not description.strip():
        return line + "\n"
    body = description.rstrip("\n")
    return f"{body}\n\n{line}\n"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="cmd", required=True)

    render = commands.add_parser("render", help="build a stamp line")
    kinds = render.add_subparsers(dest="kind", required=True)
    size = kinds.add_parser("size", help="Size budget line")
    size.add_argument("--band", required=True)
    size.add_argument("--lines", required=True, type=int)
    size.add_argument("--flags", default="", help="comma-separated expected flags; empty means none")
    sliced = kinds.add_parser("sliced", help="Sliced line")
    sliced.add_argument("--keys", required=True, nargs="+")

    apply_cmd = commands.add_parser("apply", help="replace or append a line in a description")
    apply_cmd.add_argument("--line", required=True)
    apply_cmd.add_argument("--file", help="description file; stdin when omitted")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.cmd == "render":
        if args.kind == "size":
            flags = args.flags.split(",") if args.flags else []
            print(render_size_budget(args.band, args.lines, flags))
        else:
            print(render_sliced(args.keys))
        return 0
    if args.file:
        with open(args.file, encoding="utf-8") as handle:
            text = handle.read()
    else:
        text = sys.stdin.read()
    sys.stdout.write(apply_line(text, args.line))
    return 0


if __name__ == "__main__":
    sys.exit(main())
