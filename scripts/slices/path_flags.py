#!/usr/bin/env python3
"""Flag a slice's files by path pattern.

Input: a slice spec JSON with files[] (each an object with a "path", or a bare path string).
Output: a JSON list of {name, source: "path", matched: <path>, rule: <pattern>}, one entry per
flag even when several files match (the first matching file, in input order, is reported).

Usage: path_flags.py [slice.json]   (reads stdin when no file is given)
"""
import json
import pathlib
import re
import sys

RULES_PATH = (pathlib.Path(__file__).resolve().parents[2]
              / "resources" / "slices" / "path-flag-rules.json")


def glob_to_regex(pattern):
    """`**/` spans zero or more directories, `**` spans anything, `*` and `?` stay in one segment."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def load_rules(path=RULES_PATH):
    with open(path) as fh:
        return json.load(fh)["rules"]


def normalize(path):
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def file_paths(spec):
    paths = []
    for entry in spec.get("files") or []:
        path = entry.get("path") if isinstance(entry, dict) else entry
        if isinstance(path, str) and path:
            paths.append(path)
    return paths


def flag_paths(spec, rules=None):
    rules = load_rules() if rules is None else rules
    paths = file_paths(spec)
    flags = []
    for rule in rules:
        compiled = [(p, glob_to_regex(p)) for p in rule["patterns"]]
        for path in paths:
            norm = normalize(path)
            hit = next((p for p, rx in compiled if rx.match(norm)), None)
            if hit:
                flags.append({"name": rule["flag"], "source": "path",
                              "matched": path, "rule": hit})
                break
    return flags


def main(argv):
    raw = pathlib.Path(argv[1]).read_text() if len(argv) > 1 else sys.stdin.read()
    print(json.dumps(flag_paths(json.loads(raw)), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
