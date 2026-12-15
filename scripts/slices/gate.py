#!/usr/bin/env python3
"""Gate one slice: size label, review label and green/yellow/red/blue band.

Usage: gate.py --thresholds t.json --spec slice.json --scorer scorer.json
               [--path-flags flags.json] [--waive NAME ...]

Inputs:
  thresholds  output of bot_config.py (its "thresholds" key is used when present)
  spec        slice spec: files[] (objects with "path", or bare paths),
              est_code_lines (int), floor (bool)
  scorer      {score: int, flags: [name | {name}]}
  path-flags  output of path_flags.py: [{name, source: "path", ...}]
  waive       flag names to keep in the output but ignore for labels and bands

decide() is a port of score_pr.py decide(): the one scorer result stands in for
both models, so size takes the max over both cut sets and "agreed" flags are
all active flags.

Output JSON: {size_label, review_label, band, band_reason, flags[]}
"""
import argparse
import fnmatch
import json
import sys

ALWAYS_RUNTIME_DIRS = ("/.github/", "/.claude/")
SIZE_LABELS = {1: "complexity: XS (1pt)", 2: "complexity: S (2pt)",
               3: "complexity: M (3pt)", 5: "complexity: L (5pt)"}
REVIEW_LABELS = {"skip": "review: skip", "skim": "review: skim",
                 "check flags": "review: check flags", "thorough": "review: thorough"}

GREEN_MAX_LINES = 150
RED_LINES = 300
MIN_SCORE, MAX_SCORE = 1, 10
SKIP_SCORE_MAX = 2
YELLOW_SCORE = 3
RED_SCORE = 4


def bucket_pts(score, cuts, pts):
    for index, cut in enumerate(cuts):
        if score <= cut:
            return pts[index]
    return pts[3]


def is_non_runtime(path, patterns):
    if any(directory in f"/{path}" for directory in ALWAYS_RUNTIME_DIRS):
        return False
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def paths_non_runtime(paths, patterns):
    return bool(paths) and all(is_non_runtime(path, patterns) for path in paths)


def spec_paths(spec):
    out = []
    for entry in spec.get("files") or []:
        path = entry.get("path") if isinstance(entry, dict) else entry
        if isinstance(path, str) and path:
            out.append(path)
    return out


def decide(score, flags, code_lines, non_runtime, th):
    """Return (size_label, review_label, reason). `flags` are active flag names."""
    pts = max(bucket_pts(score, cuts, th["PTS"]) for cuts in th["CUTS"].values())
    size_label = SIZE_LABELS[pts]
    nonblocking = set(th["NON_BLOCKING_FLAGS"])
    agreed = sorted(set(flags))
    blocking = [name for name in agreed if name not in nonblocking]
    flags_str = f"agreed flags: {', '.join(agreed)}" if agreed else "no agreed flags"
    limit_score, limit_lines = th["THOROUGH_SCORE"], th["THOROUGH_CODE_LINES"]
    path_capped = non_runtime and not blocking

    if not path_capped and score > limit_score:
        return size_label, REVIEW_LABELS["thorough"], f"thorough because score {score}; {flags_str}."
    if not path_capped and code_lines >= limit_lines:
        return (size_label, REVIEW_LABELS["thorough"],
                f"thorough because {code_lines} lines changed (limit {limit_lines}); {flags_str}.")
    if blocking:
        return (size_label, REVIEW_LABELS["check flags"],
                f"check flags because of flags: {', '.join(blocking)}.")
    if "spec-only" in agreed:
        return size_label, REVIEW_LABELS["skim"], "spec-only: one quick pass."
    if score <= SKIP_SCORE_MAX:
        return size_label, REVIEW_LABELS["skip"], "Score 1-2; no flags."
    if path_capped:
        return size_label, REVIEW_LABELS["skim"], "skim because every changed file is non-runtime; no flags."
    return (size_label, REVIEW_LABELS["skim"],
            f"skim: score at most {limit_score} and {code_lines} lines (limit {limit_lines}); no flags.")


def merge_flags(path_flags, scorer_flags, waived):
    waived = set(waived)
    merged, seen = [], set()
    for source, items in (("path", path_flags or []), ("scorer", scorer_flags or [])):
        for item in items:
            name = item.get("name") if isinstance(item, dict) else item
            if not name or (name, source) in seen:
                continue
            seen.add((name, source))
            merged.append({"name": name, "source": source, "waived": name in waived})
    return merged


def band_for(score, lines, active, floor):
    if score >= RED_SCORE:
        return "red", f"score {score} is {RED_SCORE} or higher"
    if lines >= RED_LINES:
        return "red", f"{lines} lines is {RED_LINES} or more"
    if active:
        names = ", ".join(sorted({flag["name"] for flag in active}))
        if floor:
            return "blue", f"active flags on a floor slice: {names}"
        return "red", f"active flags on a non-floor slice: {names}"
    if score >= YELLOW_SCORE:
        return "yellow", f"score {score}"
    if lines > GREEN_MAX_LINES:
        return "yellow", f"{lines} lines is over {GREEN_MAX_LINES}"
    return "green", f"score {score}, {lines} lines, no active flags"


def gate(thresholds, spec, scorer, path_flags=None, waived=()):
    th = thresholds.get("thresholds", thresholds)
    flags = merge_flags(path_flags, scorer.get("flags"), waived)
    active = [flag for flag in flags if not flag["waived"]]
    score = scorer["score"]
    if type(score) is not int or not MIN_SCORE <= score <= MAX_SCORE:
        raise ValueError(f"score {score!r} is not an integer from {MIN_SCORE} to {MAX_SCORE}")
    lines = int(spec.get("est_code_lines") or 0)
    non_runtime = paths_non_runtime(spec_paths(spec), th["NON_RUNTIME_PATTERNS"])
    size_label, review_label, _ = decide(
        score, [flag["name"] for flag in active], lines, non_runtime, th)
    nonblocking = set(th["NON_BLOCKING_FLAGS"])
    blocking = [flag for flag in active if flag["name"] not in nonblocking]
    band, reason = band_for(score, lines, blocking, bool(spec.get("floor")))
    return {"size_label": size_label, "review_label": review_label,
            "band": band, "band_reason": reason, "flags": flags}


def _load(path):
    with open(path) as fh:
        return json.load(fh)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--thresholds", required=True)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--scorer", required=True)
    parser.add_argument("--path-flags")
    parser.add_argument("--waive", nargs="*", default=[])
    args = parser.parse_args(argv)
    try:
        result = gate(_load(args.thresholds), _load(args.spec), _load(args.scorer),
                      _load(args.path_flags) if args.path_flags else [], args.waive)
    except ValueError as err:
        print(f"gate: {err}", file=sys.stderr)
        return 1
    json.dump(result, sys.stdout, indent=2)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
