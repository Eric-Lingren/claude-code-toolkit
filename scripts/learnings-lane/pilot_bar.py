#!/usr/bin/env python3
"""pilot_bar.py: record the user's pilot review and check the pilot's success metrics.

What: a pilot is one full rebuild of one skill's test suite. "Completed" = ran end to end. "Passed" = meets every
  success metric of its seed. Completed but not passed is not a run failure (CONTEXT.md).
  record: writes runs/<skill>/review.json from a review file (JSON). Shape:
    {"grouping": "y"|"n",
     "assertions": {"<general assertion name>": {"decision": "keep"|"edit"|"drop", "wording": "<new text, edit only>"}},
     "spot_checks": [{"case_id": "...", "result": "agree"|"disagree"}]}
    Rejected (nothing written) when grouping is missing, a general assertion in general_assertions.json is skipped,
    an assertion is unknown, a decision is invalid, an edit has no wording, or a spot-check has no valid result.
  check: prints "met" or "missed" per metric, then "passed", "completed but not passed" or "not completed".
    1 rebuild ran end to end: grouping.txt, general_assertions.json, eval.json and pilot-cost.md exist, and
      pilot-cost.md records cost (USD) and minutes above zero
    2 calibration: at least 5 known-bad and 5 known-good outputs, and the judge trust record exists and is trusted
      (an untrusted record never lets the pilot pass)
    3 at least 10 regression cases admitted (non-retired scenarios in eval.json). Open cases are not counted; they are
      reported on their own line from open_cases.json with their count per correction kind. The detail says which missed.
    4 grouping answered and every general assertion reviewed (review.json)
    5 about 20 verdicts spot-checked (20, or all when spot_check.json holds fewer)
    6 every output file scrubbed (scrub_check finds nothing)
    7 cost reported per step and model against the to-seed pilot (pilot-cost.md sections)
    "completed" needs metric 1; "passed" needs all seven.
Usage: pilot_bar.py record --skill NAME --review FILE [--runs-dir DIR]
       pilot_bar.py check --skill NAME [--runs-dir DIR] [--names FILE]
  check exit: 0 passed, 1 otherwise. record exit: 0 written, 2 rejected.
  Default runs dir: claude-code-shared/skills/improve-skill-benchmarks/runs/<skill>
  Client names for the scrub come from --names or env LANE_SCRUB_NAMES.
Who: run by hand after a pilot rebuild; nothing automated calls it.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

scrub_check = load_module("scrub_check", HERE / "scrub_check.py")

RUNS_DIR = HERE.parents[1] / "skills" / "improve-skill-benchmarks" / "runs"
DECISIONS = ("keep", "edit", "drop")
SPOT_RESULTS = ("agree", "disagree")
MIN_CALIBRATION = 5
MIN_CASES = 10
SPOT_TARGET = 20
PILOT_FILES = ("grouping.txt", "general_assertions.json", "eval.json", "pilot-cost.md")


class ReviewError(ValueError):
    pass


def _json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return default


def general_assertion_names(runs_dir):
    data = _json(Path(runs_dir) / "general_assertions.json", {})
    items = data.get("assertions") if isinstance(data, dict) else None
    return [a["name"] for a in items or [] if isinstance(a, dict) and a.get("name")]


def validate_review(review, names):
    """Raise ReviewError listing every problem; return a normalized review otherwise."""
    problems = []
    if not isinstance(review, dict):
        raise ReviewError("review must be a JSON object")
    grouping = review.get("grouping")
    if grouping not in ("y", "n"):
        problems.append("grouping must be y or n")
    assertions = review.get("assertions")
    assertions = assertions if isinstance(assertions, dict) else {}
    for name in names:
        if name not in assertions:
            problems.append(f"general assertion skipped: {name}")
    out_assertions = {}
    for name, entry in assertions.items():
        if name not in names:
            problems.append(f"unknown general assertion: {name}")
            continue
        entry = entry if isinstance(entry, dict) else {}
        decision = entry.get("decision")
        if decision not in DECISIONS:
            problems.append(f"{name}: decision must be keep, edit or drop")
            continue
        out = {"decision": decision}
        if decision == "edit":
            wording = entry.get("wording")
            if not isinstance(wording, str) or not wording.strip():
                problems.append(f"{name}: edit needs the edited wording")
                continue
            out["wording"] = wording.strip()
        out_assertions[name] = out
    spots = review.get("spot_checks")
    spots = spots if isinstance(spots, list) else []
    out_spots = []
    for i, s in enumerate(spots):
        if not isinstance(s, dict) or not s.get("case_id") or s.get("result") not in SPOT_RESULTS:
            problems.append(f"spot_checks[{i}]: needs case_id and result agree or disagree")
            continue
        out_spots.append({"case_id": s["case_id"], "result": s["result"]})
    if problems:
        raise ReviewError("; ".join(problems))
    return {"grouping": grouping, "assertions": out_assertions, "spot_checks": out_spots}


def record_review(runs_dir, review):
    """Validate against the run's general assertions and write review.json. Returns the written review."""
    clean = validate_review(review, general_assertion_names(runs_dir))
    p = Path(runs_dir) / "review.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(clean, indent=2) + "\n")
    return clean


def _cost_figure(text, label):
    m = re.search(r"^\|\s*" + re.escape(label) + r"\s*\|\s*([0-9.]+)\s*\|", text, re.M)
    return float(m.group(1)) if m else 0.0


def _cost_text(runs_dir):
    try:
        return (Path(runs_dir) / "pilot-cost.md").read_text()
    except OSError:
        return ""


def open_summary(runs_dir):
    """Open cases (open_cases.json, written by the rebuild): count, per correction kind, held-out/tuning split."""
    data = _json(Path(runs_dir) / "open_cases.json", {}) or {}
    by_kind = {}
    for s in data.get("scenarios") or []:
        if not isinstance(s, dict):
            continue
        k = by_kind.setdefault(s.get("correction_kind") or "unknown", {"open": 0, "held_out": 0, "tuning": 0})
        k["open"] += 1
        k["held_out" if s.get("held_out") is True else "tuning"] += 1
    return {"open": sum(v["open"] for v in by_kind.values()), "held_out": sum(v["held_out"] for v in by_kind.values()),
            "tuning": sum(v["tuning"] for v in by_kind.values()), "by_kind": by_kind}


def evaluate(runs_dir, names=()):
    """[(metric id, label, met bool, detail)] in order."""
    runs_dir = Path(runs_dir)
    cost = _cost_text(runs_dir)
    review = _json(runs_dir / "review.json", {}) or {}
    results = []

    def add(key, label, met, detail=""):
        results.append((key, label, bool(met), detail))

    missing = [f for f in PILOT_FILES if not (runs_dir / f).is_file()]
    usd, minutes = _cost_figure(cost, "total USD"), _cost_figure(cost, "total minutes")
    add("end_to_end", "rebuild ran end to end with cost and minutes recorded",
        not missing and usd > 0 and minutes > 0,
        f"missing {', '.join(missing)}" if missing else f"usd {usd}, minutes {minutes}")

    cal = _json(runs_dir / "calibration.json", {}) or {}
    bad, good = len(cal.get("known_bad") or []), len(cal.get("known_good") or [])
    trust = _json(runs_dir / "judge_trust.json")
    trusted = bool(trust) and trust.get("trusted") is True and not trust.get("failures")
    add("calibration", "calibration holds 5+ known-bad and 5+ known-good and the judge setup passes all",
        bad >= MIN_CALIBRATION and good >= MIN_CALIBRATION and trusted,
        f"known_bad {bad}, known_good {good}, judge " + ("trusted" if trusted else "untrusted or no trust record"))

    ev = _json(runs_dir / "eval.json", {}) or {}
    cases = [s for s in ev.get("scenarios") or [] if isinstance(s, dict) and not s.get("retired")]
    opened = open_summary(runs_dir)
    add("cases", f"at least {MIN_CASES} regression cases admitted", len(cases) >= MIN_CASES,
        f"{len(cases)} regression admitted of {MIN_CASES} needed, {opened['open']} open (not counted)"
        + ("" if len(cases) >= MIN_CASES else "; missed: regression cases"))

    expected = general_assertion_names(runs_dir)
    reviewed = review.get("assertions") or {}
    unreviewed = [n for n in expected if n not in reviewed]
    add("assertions_reviewed", "grouping answered and every general assertion reviewed",
        review.get("grouping") in ("y", "n") and bool(expected) and not unreviewed,
        f"unreviewed: {', '.join(unreviewed)}" if unreviewed else f"{len(reviewed)} reviewed")

    available = len((_json(runs_dir / "spot_check.json", {}) or {}).get("verdicts") or [])
    need = min(SPOT_TARGET, available) if available else SPOT_TARGET
    done = len(review.get("spot_checks") or [])
    add("spot_checked", f"about {SPOT_TARGET} verdicts spot-checked", done >= need, f"{done} of {need}")

    names_file = os.environ.get("LANE_SCRUB_NAMES")
    if not names and names_file and Path(names_file).is_file():
        names = [l.strip() for l in Path(names_file).read_text().splitlines() if l.strip()]
    hits = scrub_check.scan_dir(runs_dir, list(names))
    add("scrubbed", "every output file scrubbed", not hits, f"{len(hits)} hits")

    add("cost_reported", "cost reported per step and model against the to-seed pilot",
        "## Per step\n" in cost and "## Per step and model" in cost and "## Against the to-seed pilot" in cost,
        "pilot-cost.md" if cost else "no pilot-cost.md")
    return results


def verdict(results):
    by = {k: met for k, _, met, _ in results}
    if all(by.values()):
        return "passed"
    return "completed but not passed" if by.get("end_to_end") else "not completed"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("record", "check"):
        p = sub.add_parser(name)
        p.add_argument("--skill", required=True)
        p.add_argument("--runs-dir")
    sub.choices["record"].add_argument("--review", required=True)
    sub.choices["check"].add_argument("--names")
    args = ap.parse_args(argv)
    runs_dir = Path(args.runs_dir) if args.runs_dir else RUNS_DIR / args.skill
    if args.cmd == "record":
        try:
            record_review(runs_dir, json.loads(Path(args.review).read_text()))
        except (ReviewError, OSError, ValueError) as e:
            print(f"rejected: {e}", file=sys.stderr)
            return 2
        print(runs_dir / "review.json")
        return 0
    names = [l.strip() for l in Path(args.names).read_text().splitlines() if l.strip()] if args.names else []
    results = evaluate(runs_dir, names)
    for _, label, met, detail in results:
        print(f"{'met' if met else 'missed'}: {label} ({detail})")
    o = open_summary(runs_dir)
    per_kind = ", ".join(f"{k} {v['open']}" for k, v in sorted(o["by_kind"].items())) or "none"
    print(f"open cases (reported, not in the bar): {o['open']} (held out {o['held_out']}, tuning {o['tuning']}); per kind: {per_kind}")
    v = verdict(results)
    print(v)
    return 0 if v == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
