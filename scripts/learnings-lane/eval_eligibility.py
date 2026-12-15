#!/usr/bin/env python3
"""eval_eligibility.py: which skills may carry an eval, and which correction kinds apply to each.

Usage: eval_eligibility.py [--learnings FILE] [--state FILE] [--save] [--json] [--examples N]

What:
  1. Eligibility. A skill is eligible once it has config.EVAL_ELIGIBLE_MIN_CORRECTIONS (10) or more usable corrections in
     the learnings file. Usable = status is not "invalid". A correction is a row with improves_type "skill"; agents
     (and process / contract rows) are out of scope. Eligibility is one way: a skill recorded in the state file
     (config.EVAL_ELIGIBILITY_FILE in the lane state dir) stays eligible even if corrections are later marked invalid.
     The state file is only written with --save.
  2. Sorting. Each eligible skill's usable learnings are sorted against the committed correction kinds (KINDS below).
     A row's stored `correction_kind` is used when it is one of the known kinds (KINDS or PROPOSED_KINDS). Only when the
     field is absent, "unsorted" or unknown do keyword rules over the row's `problem` and `lesson` text decide: a row
     matching no draft kind is sorted against the PROPOSED_KINDS (new kinds to review); a row matching none is
     "unsorted". Both lists live in correction_kinds.json.
     The `cause` and `cause_label` fields are never read: `cause` records where in the pipeline a mistake started, not
     what was wrong with the output (TEXT_FIELDS is the whole list of fields the word match reads).
  3. Applicability. A kind applies to a skill once it has config.KIND_APPLY_MIN_CORRECTIONS (3) or more real corrections
     of that kind. `validity` applies whenever the skill outputs a contract format (CONTRACT_SKILLS), whatever its count.
  4. Draft list. The CLI prints, per eligible skill, each kind with its count, whether it applies, and one example, for
     the user to edit. The keyword sort is a first pass for the user's review, not a verdict.
Who: the learnings lane benchmark path (eval builder); read-only apart from --save.
"""
import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("lane_config", HERE / "config.py")

# The only row fields the word match reads. `cause` and `cause_label` are deliberately absent.
TEXT_FIELDS = ("problem", "lesson")

# The committed correction-kind list (reviewed in T-0723). `kinds` maps each kind to regexes searched in the row text,
# in tie-break order (earlier wins a tie). `proposed` holds candidate new kinds for review; it may be empty.
KINDS_FILE = HERE / "correction_kinds.json"


def load_kinds(path=KINDS_FILE):
    """(kinds, proposed) from the committed kind list file."""
    data = json.loads(Path(path).read_text())
    return data["kinds"], data.get("proposed") or {}


KINDS, PROPOSED_KINDS = load_kinds()

# Skills whose output is a contract format, mapped to the contract that holds the shape (relative to claude-code-shared/).
# `validity` applies to each whatever its correction count. The list lives in contract_skills.json; contract_validity.py runs the check.
CONTRACT_SKILLS = json.loads((HERE / "contract_skills.json").read_text())["skills"]

UNSORTED = "unsorted"


def load_rows(path):
    """Every JSON object in the learnings file; blank and unparseable lines are skipped."""
    rows = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def is_usable(row):
    """A usable correction is any row not marked invalid."""
    return row.get("status") != "invalid"


def is_skill_correction(row):
    """Skill corrections only; agents, process and contract rows are out of scope."""
    return row.get("improves_type") == "skill" and bool(row.get("improves"))


def usable_counts(rows):
    """{skill: number of usable skill corrections}."""
    counts = {}
    for row in rows:
        if is_skill_correction(row) and is_usable(row):
            counts[row["improves"]] = counts.get(row["improves"], 0) + 1
    return counts


def compute_eligible(rows, prior=(), minimum=None):
    """Sorted skills with at least `minimum` usable corrections, plus every skill in `prior` (one way)."""
    minimum = config.EVAL_ELIGIBLE_MIN_CORRECTIONS if minimum is None else minimum
    reached = {skill for skill, n in usable_counts(rows).items() if n >= minimum}
    return sorted(reached | set(prior))


def _text(row):
    return " ".join(str(row.get(f) or "") for f in TEXT_FIELDS).lower()


def _score(text, patterns):
    return sum(1 for p in patterns if re.search(p, text))


def _best(text, table):
    best, best_score = None, 0
    for kind, patterns in table.items():
        score = _score(text, patterns)
        if score > best_score:
            best, best_score = kind, score
    return best


def classify(row):
    """(kind, is_draft_kind) for one row. A stored `correction_kind` that is a known kind is returned as is. Otherwise
    the word match decides: a draft kind wins; else a proposed kind; else (UNSORTED, False).

    Reads `correction_kind` and TEXT_FIELDS only. Never reads `cause` or `cause_label`."""
    stored = row.get("correction_kind")
    if isinstance(stored, str):
        if stored in KINDS:
            return stored, True
        if stored in PROPOSED_KINDS:
            return stored, False
    text = _text(row)
    kind = _best(text, KINDS)
    if kind:
        return kind, True
    kind = _best(text, PROPOSED_KINDS)
    if kind:
        return kind, False
    return UNSORTED, False


def kinds_applying(kind_counts, skill, minimum=None, contract_skills=None):
    """Kinds that apply to `skill`: count >= minimum, plus validity for a contract-format skill. Draft kinds only."""
    minimum = config.KIND_APPLY_MIN_CORRECTIONS if minimum is None else minimum
    contract_skills = CONTRACT_SKILLS if contract_skills is None else contract_skills
    applies = {k for k in KINDS if kind_counts.get(k, 0) >= minimum}
    if skill in contract_skills:
        applies.add("validity")
    return [k for k in KINDS if k in applies]


def build_report(rows, prior=(), minimum=None, kind_minimum=None, contract_skills=None):
    """{eligible: [...], skills: {skill: {usable, kinds: {kind: {count, draft, example}}, applies: [...]}}}."""
    eligible = compute_eligible(rows, prior, minimum)
    sorted_rows = {s: {} for s in eligible}
    for row in rows:
        skill = row.get("improves")
        if skill in sorted_rows and is_skill_correction(row) and is_usable(row):
            kind, draft = classify(row)
            entry = sorted_rows[skill].setdefault(kind, {"count": 0, "draft": draft, "example": None})
            entry["count"] += 1
            if entry["example"] is None:
                entry["example"] = {"id": row.get("id"), "problem": row.get("problem")}
    counts = usable_counts(rows)
    skills = {}
    for skill in eligible:
        kinds = sorted_rows[skill]
        skills[skill] = {
            "usable": counts.get(skill, 0),
            "kinds": kinds,
            "applies": kinds_applying({k: v["count"] for k, v in kinds.items()}, skill, kind_minimum, contract_skills),
        }
    return {"eligible": eligible, "skills": skills}


def _clip(text, width):
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[: width - 3] + "..."


def render(report, example_width=160):
    """The draft kind list for the user to edit, as text."""
    out = [f"Eligible skills ({len(report['eligible'])}): " + ", ".join(report["eligible"]), ""]
    for skill in report["eligible"]:
        info = report["skills"][skill]
        out.append(f"{skill}: {info['usable']} usable corrections; applies: {', '.join(info['applies']) or 'none'}")
        order = list(KINDS) + list(PROPOSED_KINDS) + [UNSORTED]
        for kind in order:
            entry = info["kinds"].get(kind)
            contract = kind == "validity" and skill in CONTRACT_SKILLS
            if entry is None and not contract:
                continue
            count = entry["count"] if entry else 0
            tag = "applies" if kind in info["applies"] else "below bar"
            if kind in PROPOSED_KINDS:
                tag = "proposed"
            elif kind == UNSORTED:
                tag = "no kind fits"
            if contract:
                tag += ", contract format"
            line = f"  {kind:<13} {count:>3}  ({tag})"
            if entry:
                line += f"  e.g. {_clip(entry['example']['problem'], example_width)}"
            out.append(line)
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def load_state(path):
    """Skills recorded as eligible; a missing or unreadable file counts as empty."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return []
    skills = data.get("eligible") if isinstance(data, dict) else None
    return [s for s in skills if isinstance(s, str)] if isinstance(skills, list) else []


def save_state(path, eligible):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"eligible": sorted(eligible)}, indent=2) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Eval eligibility and a draft correction-kind list.")
    ap.add_argument("--learnings", default=str(config.UNIFIED), help="unified-learnings.jsonl (default: the repo's)")
    ap.add_argument("--state", default=None, help="one-way eligibility file (default: config.EVAL_ELIGIBILITY_FILE in the lane state dir)")
    ap.add_argument("--save", action="store_true", help="write the eligible list to the state file")
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    ap.add_argument("--examples", type=int, default=160, help="characters of the example shown per kind")
    args = ap.parse_args(argv)
    state = Path(args.state) if args.state else Path(config.state_dir()) / config.EVAL_ELIGIBILITY_FILE
    report = build_report(load_rows(args.learnings), prior=load_state(state))
    if args.save:
        save_state(state, report["eligible"])
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(render(report, args.examples), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
