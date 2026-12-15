#!/usr/bin/env python3
"""backfill_correction_kinds.py: give learnings that lack a correction kind one, with one summary and one approval.

What: two steps.
  - Rows considered: no correction_kind, or 'unsorted' (so rows captured later as unsorted are picked up by the same pass).
  - propose sends every such row to a cheap model (config CORRECTION_KIND_MODEL) and writes a proposal file plus a
    plain-text summary. It never writes the learnings file. There is no word-match pass: checked over the whole
    learnings file, the eval_eligibility.classify word match agreed with the model on only 208 of 525 rows.
  - Proposal file: {"model", "model_picks": [...], "unplaced": [...]}. Each entry is {id, kind, reason, problem, lesson};
    kind is null on an unplaced entry. apply also reads a "word_match" list, written by older runs.
  - A row with no id cannot be written, so it is left out of the file and only counted in the summary.
  - A failed model call, or an answer that is not a known kind, leaves that row unplaced.
  - propose saves the proposal file after every model call, so an interrupted run keeps its picks (the summary is only
    written at the end). Run it again with the same --out to resume: model_picks entries already in that file are kept,
    with any edit to their kind, unless the row's problem or lesson changed. Unplaced rows are asked again.
    Delete the file to have every pick made again.
  - apply reads the proposal file, which the user may edit to fix picks (or to set a kind on an unplaced entry). It writes
    nothing without --approve (one approval for the whole file), and only through update-learning.py (--correction-kind).
    An entry whose kind is null or 'unsorted' is not written. The whole file is checked first: an unknown kind, an entry
    with no id or kind, one id with two kinds, or an id not in the learnings file stops apply with nothing written.
    A row that already has a kind in the learnings file (set after propose, or by an earlier apply) is never
    overwritten: apply skips it, reports it, and writes the rest.
  - Cost: the claude call goes through validator_stage.shell_agent, so with LANE_COST_FILE set each call's cost is logged with its model.
CLI: backfill_correction_kinds.py propose --out FILE [--summary FILE (default: FILE.summary.txt)] [--learnings FILE]
     backfill_correction_kinds.py apply FILE [--approve]
Environment: LOG_LEARNING_DEST — the learnings dir, as in update-learning.py.
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", HERE / "config.py")
validator_stage = load_module("validator_stage", HERE / "validator_stage.py")
eval_eligibility = load_module("eval_eligibility", HERE / "eval_eligibility.py")

PROMPT = HERE / "correction_kind_prompt.md"
UPDATE_LEARNING = HERE.parent / "learning" / "update-learning.py"
SCHEMA = HERE.parent.parent / "contracts" / "learning-schema.json"
UNSORTED = eval_eligibility.UNSORTED
ENTRY_LISTS = ("model_picks", "unplaced")
OLDER_LISTS = ("word_match",)  # written by proposals from before the word-match pass was dropped; apply still reads it
SUMMARY_TEXT_CHARS = 160


def known_kinds():
    """The kinds a row can be placed in: the schema enum capture is held to, minus unsorted."""
    return [k for k in json.loads(SCHEMA.read_text())["properties"]["correction_kind"]["enum"] if k != UNSORTED]


def learnings_file():
    """The file update-learning.py writes."""
    dest = os.environ.get("LOG_LEARNING_DEST")
    return Path(dest) / "unified-learnings.jsonl" if dest else Path(config.UNIFIED)


def make_matcher():
    """Matcher backed by claude -p with the step's own model setting."""
    return validator_stage.shell_agent(shlex.join(
        [validator_stage.claude_bin(), "-p", PROMPT.read_text(), "--model", config.CORRECTION_KIND_MODEL,
         *config.CLAUDE_RESTRICT_ARGS, *validator_stage.cost_args()]))


def needs_kind(row):
    return row.get("correction_kind") in (None, UNSORTED)


def ask_model(row, kinds, matcher):
    """(kind | None, reason) for one row; a failed call or an unknown answer places nothing."""
    request = {"learning": {key: row.get(key) for key in ("id", "problem", "lesson", "fix")}, "kinds": kinds}
    try:
        out = matcher(request)
    except Exception as e:  # one failed call leaves that row unplaced
        return None, f"model call failed: {e}"
    if not isinstance(out, dict) or not out:
        return None, "model gave no readable answer"
    reason = " ".join(str(out.get("reason") or "").split())
    kind = out.get("kind")
    if kind in kinds:
        return kind, reason
    return None, reason or f"model answered {json.dumps(kind)}"


def write_proposal(path, proposal):
    """Replace the file in one step, so an interrupt mid-write cannot cut off the picks already saved."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(proposal, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def saved_picks(path):
    """{id: entry} for the model picks already in an earlier proposal file; {} when there is none to read."""
    try:
        entries = json.loads(path.read_text())["model_picks"]
        return {e["id"]: e for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def propose(rows, matcher, saved=None, save=lambda proposal: None):
    """The proposal for every row still missing a kind. A pick in `saved` is kept, not asked again, while its row's
    problem and lesson are unchanged. save(proposal so far) runs after each model call; nothing else is written."""
    kinds = known_kinds()
    result = {"model": config.CORRECTION_KIND_MODEL, **{name: [] for name in ENTRY_LISTS}, "no_id": 0}
    to_place = []
    for row in rows:
        if not needs_kind(row):
            continue
        if not row.get("id"):
            result["no_id"] += 1
            continue
        old = (saved or {}).get(row["id"])
        if old and old.get("kind") in kinds and all(old.get(key) == row.get(key) for key in ("problem", "lesson")):
            result["model_picks"].append(old)  # all kept picks go in before the first save, so no save drops one
        else:
            to_place.append(row)
    for row in to_place:
        kind, reason = ask_model(row, kinds, matcher)
        result["model_picks" if kind else "unplaced"].append(
            {"id": row["id"], "kind": kind, "reason": reason, "problem": row.get("problem"), "lesson": row.get("lesson")})
        save(result)
    return result


def _clip(text):
    text = " ".join(str(text or "").split())
    return text if len(text) <= SUMMARY_TEXT_CHARS else text[: SUMMARY_TEXT_CHARS - 3] + "..."


def _picks_section(title, entries):
    """Count per kind, with a few examples each."""
    by_kind = {}
    for entry in entries:
        by_kind.setdefault(entry["kind"], []).append(entry)
    lines = [f"{title} ({len(entries)})"]
    for kind in known_kinds():
        found = by_kind.get(kind)
        if not found:
            continue
        lines.append(f"  {kind}: {len(found)}")
        lines += [f"    - {_clip(e['problem'])} [{e['id']}]" for e in found[: config.CORRECTION_KIND_EXAMPLES]]
    return lines + [""]


def render_summary(proposal, proposal_path):
    placed = len(proposal["model_picks"])
    lines = [
        f"Correction kind backfill: {placed} rows have a proposed kind, {len(proposal['unplaced'])} do not. Nothing is written yet.",
        f"Every pick is in {proposal_path}. Edit a 'kind' there to fix it.",
        f"Then: backfill_correction_kinds.py apply {shlex.quote(str(proposal_path))} --approve",
        "",
        *_picks_section("Model picks", proposal["model_picks"]),
        f"Not placed ({len(proposal['unplaced'])}), will not be written unless you set a kind",
    ]
    lines += [f"  - {e['id']}: {_clip(e['problem'])} (reason: {_clip(e['reason'])})" for e in proposal["unplaced"]]
    if proposal["no_id"]:
        lines.append(f"Rows with no id, which cannot be written: {proposal['no_id']}")
    return "\n".join(lines).rstrip() + "\n"


def run_propose(args):
    out = Path(args.out).resolve()
    summary_path = Path(args.summary).resolve() if args.summary else out.with_name(out.name + ".summary.txt")
    source = Path(args.learnings) if args.learnings else learnings_file()
    if {out, summary_path} & {source.resolve(), learnings_file().resolve()}:
        print("--out and --summary must not be the learnings file", file=sys.stderr)
        return 1
    if out == summary_path:  # the summary would overwrite the proposal after every model call was paid for
        print("--out and --summary must be different files", file=sys.stderr)
        return 1
    for path in (out, summary_path):  # before the model calls, so a bad path never throws away paid picks
        path.parent.mkdir(parents=True, exist_ok=True)
    result = propose(config.read_jsonl(source, dicts_only=True), make_matcher(),
                     saved=saved_picks(out), save=lambda partial: write_proposal(out, partial))
    summary = render_summary(result, out)
    write_proposal(out, result)
    summary_path.write_text(summary)
    print(summary, end="")
    return 0


def picks_to_write(proposal, rows):
    """({kind: [ids]} to write, [skip notes]). ValueError names the first problem; nothing may be written then."""
    if not isinstance(proposal, dict) or not all(isinstance(proposal.get(name), list) for name in ENTRY_LISTS):
        raise ValueError(f"the proposal needs the lists {', '.join(ENTRY_LISTS)}")
    if not all(isinstance(proposal.get(name, []), list) for name in OLDER_LISTS):
        raise ValueError(f"{', '.join(OLDER_LISTS)} must be a list when present")
    kinds = known_kinds()
    chosen = {}
    for entry in (e for name in (*OLDER_LISTS, *ENTRY_LISTS) for e in proposal.get(name, [])):
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or "kind" not in entry:
            raise ValueError(f"every entry needs an id and a kind: {json.dumps(entry)[:SUMMARY_TEXT_CHARS]}")
        row_id, kind = entry["id"], entry["kind"]
        if kind == UNSORTED:
            kind = None
        if kind is not None and kind not in kinds:
            raise ValueError(f"invalid kind {json.dumps(kind)} for {row_id}. Must be one of: {', '.join(kinds)}, "
                             f"or null / {UNSORTED} to leave the row unwritten")
        if chosen.setdefault(row_id, kind) != kind:
            raise ValueError(f"{row_id} is listed with two different kinds")
    by_kind, skipped = {}, []
    for row_id, kind in chosen.items():
        if kind is None:
            continue
        matches = [row for row in rows if row.get("id") == row_id]
        if len(matches) != 1:
            raise ValueError(f"{row_id} matches {len(matches)} rows in the learnings file; it must match one")
        if not needs_kind(matches[0]):
            skipped.append(f"skipped {row_id}: already has kind {matches[0]['correction_kind']} (proposal: {kind})")
            continue
        by_kind.setdefault(kind, []).append(row_id)
    return by_kind, skipped


def write_picks(by_kind):
    """One update-learning.py call per kind (each atomic). Stops at the first failure; returns (rows written, error)."""
    written = 0
    for kind, ids in by_kind.items():
        flags = [flag for row_id in ids for flag in ("--id", row_id)]
        r = subprocess.run([sys.executable, str(UPDATE_LEARNING), *flags, "--correction-kind", kind],
                           capture_output=True, text=True)
        if r.returncode:
            return written, f"update failed for kind {kind}: {(r.stderr or r.stdout).strip()}"
        written += len(ids)
    return written, None


def run_apply(args):
    try:
        proposal = json.loads(Path(args.proposal).read_text())
        by_kind, skipped = picks_to_write(proposal, config.read_jsonl(learnings_file(), dicts_only=True))
    except (OSError, ValueError) as e:
        print(f"ERROR: {e}\nnothing written", file=sys.stderr)
        return 1
    for note in skipped:
        print(note)
    total = sum(len(ids) for ids in by_kind.values())
    if not args.approve:
        print(f"no --approve: nothing written ({total} rows would be written to {learnings_file()})")
        return 0
    written, error = write_picks(by_kind)
    if error:
        print(f"ERROR: {error}\nwrote {written} of {total} rows; fix the cause and run apply again", file=sys.stderr)
        return 1
    print(f"wrote {written} rows")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose")
    p.add_argument("--out", required=True, help="proposal file to write; never the learnings file")
    p.add_argument("--summary", help="summary file to write (default: <out>.summary.txt)")
    p.add_argument("--learnings", help="file to read (default: the one update-learning.py writes)")
    a = sub.add_parser("apply", allow_abbrev=False)
    a.add_argument("proposal")
    a.add_argument("--approve", action="store_true", help="approve the whole file; without it nothing is written")
    args = ap.parse_args(argv)
    return run_propose(args) if args.cmd == "propose" else run_apply(args)


if __name__ == "__main__":
    sys.exit(main())
