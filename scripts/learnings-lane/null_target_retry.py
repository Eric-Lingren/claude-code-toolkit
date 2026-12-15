#!/usr/bin/env python3
"""null_target_retry.py: learnings-lane retry pass that gives a null-target learning a skill.

What: a learning with improves null waits for manual triage. retry_rows(rows, proposer, judge, store, skills_dir)
  retries each such row once per set of candidate skills.
  - Cost bound: a row with candidates costs a proposer call and a judge call. One pass tries at most
    config.NULL_TARGET_RETRY_MAX_ROWS such rows (max_rows); the rest wait for the next pass. With retried_path set
    (default_retried_path() is the lane state dir's config.NULL_TARGET_RETRIED_FILE), a row that was tried and stayed null
    is remembered as {learning_id: candidates} and skipped until its candidates differ. The memo is written once after the
    pass, best effort; a row whose batch store failed is not remembered. A missing or corrupt memo means every row is tried.
  - Candidates are only the skills in the row's skills_run (stamped by log-learning.py from the learning's session),
    and only those whose name is a valid slug (^[a-z0-9][a-z0-9._-]*$, no '..'; checked before any path is built)
    and have a skills/<slug>/SKILL.md. A row with no skills_run, an empty one, or no existing skill file
    has no candidates: it is not retried and stays null.
  - proposer(request) returns {"improves": <slug or null>, "absence_anchor": {"ref", "quote", "terms": [...]}}.
    The slug must be one of the candidates. The anchor says the candidate's SKILL.md lacks what the learning asks for;
    "terms" are the key words that would appear if the skill already had it.
  - The script grounds the anchor itself: ref must be the candidate's own SKILL.md, terms must be non-empty, and no
    term may appear in that file (case-insensitive, whitespace collapsed). It never trusts the model for this.
  - judge(request) is a separate model call from the proposer (the independent judge: the artifact-grounding-judge
    "Retarget check"). It returns {"verdict": "pass"|"rejected", "reason"}. Only "pass" retargets the row.
  - Rows that pass are collected during the pass and written together after it: store({learning_id: slug}) is called
    once, and the writer sends every pair through one update-learning.py run (--retarget <id>=<slug> per row,
    improves_type skill): one process start and one locked rewrite of the log however many rows are retargeted.
    No pair is stored, and no retarget event is logged, when the pass retargets nothing.
    If the batch write fails, the pass still finishes: each row that would have been retargeted logs a
    null_target_retry_store_failed event, no retarget event is logged, and every target stays null.
    On any failure (no candidates, slug outside candidates, no grounded absence anchor, judge rejection, bad output)
    nothing is written: the row's target stays null.
  - Owner pass (triage's caller of this script): gate_candidates(row) replaces candidates(row). The candidate set is
    config.OWNER_PASS_GATE_SKILLS (to-seed, to-tasks, tdd, build-code, pr-code-review) that have a SKILL.md, not skills_run;
    a gate skill that is also in the row's skills_run comes first. The absence anchor, the independent judge and the
    retry_rows flow are unchanged, selected by retry_rows(candidate_fn=gate_candidates). owner_pass(rows, proposer, judge)
    returns {learning_id: slug} for the rows that passed both checks and stores nothing (triage writes on its y). It keeps
  the retry cost bound: at most max_rows rows per pass, and with retried_path a row that stayed unowned is skipped until its
  candidates change. retry_rows(pmap=...) runs the per-row model calls in parallel; results are applied in row order.
  Prompt: null_target_proposer_prompt.md next to this file; null_target_judge_prompt.md is the judge's.
When: after a learning is logged with improves null and its transcript skills are stamped.
CLI: none.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPDATE_LEARNING = HERE.parent / "learning" / "update-learning.py"
SKILLS_DIR = HERE.parents[1] / "skills"
PROPOSER_PROMPT = HERE / "null_target_proposer_prompt.md"
ERROR_TAIL_CHARS = 300  # update-learning.py output kept in a store-failure message

sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("lane_config", HERE / "config.py")

_norm = lambda text: re.sub(r"\s+", " ", text).strip().lower()
_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]*$")


def _is_slug(name):
    """update-learning.py's improves rule: checked before a name is joined into a path."""
    return bool(_SLUG.match(name)) and ".." not in name


def is_null_target(row):
    return row.get("improves") is None and row.get("status", "captured") == "captured"


def candidates(row, skills_dir=SKILLS_DIR):
    """Skills from this row's skills_run (first-use order, deduped) that have a SKILL.md. Nothing else is a candidate."""
    run = row.get("skills_run")
    if not isinstance(run, list):
        return []
    out = []
    for name in run:
        if isinstance(name, str) and _is_slug(name) and name not in out and (Path(skills_dir) / name / "SKILL.md").is_file():
            out.append(name)
    return out


def gate_candidates(row, skills_dir=SKILLS_DIR):
    """Owner-pass candidates: the gate-class skills that have a SKILL.md. Those also in the row's skills_run come first,
    in skills_run order; the rest follow in config.OWNER_PASS_GATE_SKILLS order."""
    run = row.get("skills_run")
    ran = [name for name in run if isinstance(name, str)] if isinstance(run, list) else []
    gates = [name for name in config.OWNER_PASS_GATE_SKILLS if (Path(skills_dir) / name / "SKILL.md").is_file()]
    first = [name for name in dict.fromkeys(ran) if name in gates]
    return first + [name for name in gates if name not in first]


def grounded_absence(anchor, slug, skills_dir=SKILLS_DIR):
    """(ok, reason). The anchor must point at the candidate's SKILL.md and none of its terms may appear there."""
    if not isinstance(anchor, dict):
        return False, "no absence anchor"
    skill_file = Path(skills_dir) / slug / "SKILL.md"
    ref = anchor.get("ref")
    if not isinstance(ref, str) or Path(os.path.expanduser(ref)).resolve() != skill_file.resolve():
        return False, f"absence anchor ref is not {slug}'s SKILL.md"
    quote = anchor.get("quote")
    if not isinstance(quote, str) or not quote.strip():
        return False, "absence anchor has no quote"
    terms = anchor.get("terms")
    if not isinstance(terms, list) or not terms or not all(isinstance(term, str) and term.strip() for term in terms):
        return False, "absence anchor has no key terms"
    text = _norm(skill_file.read_text(encoding="utf-8", errors="replace"))
    for term in terms:
        if _norm(term) in text:
            return False, f"absence claim is false: {term!r} appears in {slug}'s SKILL.md"
    return True, None


def log_event(events, event):
    if not events:
        return
    path = Path(events)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps(dict(event, ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))) + "\n")


def make_store(learnings_path):
    """Writer that goes through update-learning.py against the learnings file's directory.
    store({learning_id: slug}) retargets every row in one update-learning.py run."""
    env = dict(os.environ, LOG_LEARNING_DEST=str(Path(learnings_path).parent))

    def store(retargets):
        if not retargets:
            return
        args = [sys.executable, str(UPDATE_LEARNING)]
        for learning_id, improves in retargets.items():
            args += ["--retarget", f"{learning_id}={improves}"]
        proc = subprocess.run(args, capture_output=True, text=True, env=env, check=False)
        if proc.returncode:
            raise RuntimeError(f"update-learning failed for {', '.join(retargets)}: {(proc.stderr or proc.stdout).strip()[-ERROR_TAIL_CHARS:]}")
    return store


def retry_one(row, proposer, judge, skills_dir=SKILLS_DIR, candidate_fn=candidates):
    """(slug, None) when a candidate is grounded and the judge passes it, else (None, reason).
    candidate_fn(row, skills_dir) -> the candidate slugs; candidates (skills_run) by default, gate_candidates for the owner pass."""
    cands = candidate_fn(row, skills_dir)
    if not cands:
        return None, "no candidate skills"
    proposal = proposer({"id": row["id"], "problem": row.get("problem"), "why_missed": row.get("why_missed"),
                         "lesson": row.get("lesson"), "fix": row.get("fix"), "candidates": cands})
    proposal = proposal if isinstance(proposal, dict) else {}
    slug = proposal.get("improves")
    if slug is None:
        return None, "proposer named no skill"
    if slug not in cands:
        return None, f"{slug!r} is not in this session's skills_run"
    anchor = proposal.get("absence_anchor")
    ok, reason = grounded_absence(anchor, slug, skills_dir)
    if not ok:
        return None, reason
    verdict = judge({"id": row["id"], "improves": slug, "problem": row.get("problem"), "lesson": row.get("lesson"),
                     "fix": row.get("fix"), "absence_anchor": anchor})
    verdict = verdict if isinstance(verdict, dict) else {}
    if verdict.get("verdict") != "pass":
        return None, f"judge rejected: {verdict.get('reason') or 'no verdict'}"
    return slug, None


def default_retried_path():
    return Path(config.state_dir()) / config.NULL_TARGET_RETRIED_FILE


def load_retried(path):
    """{learning_id: [candidate skills tried]}; empty on a missing or corrupt file."""
    if path is None:
        return {}
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in data.items() if isinstance(key, str) and isinstance(value, list)} if isinstance(data, dict) else {}


def save_retried(path, retried):
    """Best effort: a write failure only means those rows are tried again next pass."""
    try:
        config.ensure_private_dir(Path(path).parent)
        config.write_private_atomic(path, json.dumps(retried, sort_keys=True))
    except Exception:
        pass


def pending_rows(rows, retried, skills_dir=SKILLS_DIR, max_rows=config.NULL_TARGET_RETRY_MAX_ROWS, candidate_fn=candidates):
    """[(row, candidates)] a pass would try, in order: null-target rows only, minus rows remembered in retried against the
    same candidates, and at most max_rows rows that have candidates (a row with none costs no model call and is not capped)."""
    out, costly = [], 0
    for row in rows:
        if not is_null_target(row):
            continue
        cands = candidate_fn(row, skills_dir)
        if cands and retried.get(row["id"]) == cands:
            continue
        if cands and costly >= max_rows:
            continue
        costly += 1 if cands else 0
        out.append((row, cands))
    return out


def retry_rows(rows, proposer, judge, store, skills_dir=SKILLS_DIR, events=None, retried_path=None,
               max_rows=config.NULL_TARGET_RETRY_MAX_ROWS, candidate_fn=candidates, pmap=None):
    """Retry null-target rows. Returns {learning_id: slug} for rows that got a target.
    A row with candidates costs a proposer call and a judge call, so a pass tries at most max_rows of them and the rest
    wait for the next pass. With retried_path set, a row that stayed null is remembered against its candidate skills
    and skipped until those change; the memo is written once after the pass.
    pmap(fn, items) -> ordered list runs the per-row model calls (default: serially); the results are applied in row order.
    The retargets are stored in a single store() call after every row has been tried.
    If that write raises, nothing was retargeted: one null_target_retry_store_failed event is logged per row and {} is returned."""
    if proposer is judge:
        raise ValueError("the judge must be a separate call from the proposer")
    pmap = pmap or (lambda fn, items: [fn(item) for item in items])
    retried = load_retried(retried_path)
    picked = pending_rows(rows, retried, skills_dir, max_rows, candidate_fn)
    results = pmap(lambda item: retry_one(item[0], proposer, judge, skills_dir, candidate_fn), picked)
    left_null = {}
    retargeted = {}
    for (row, cands), (slug, reason) in zip(picked, results):
        if slug is None:
            left_null[row["id"]] = cands
            log_event(events, {"event": "null_target_retry_left_null", "learning_id": row["id"], "reason": reason})
            continue
        retargeted[row["id"]] = slug
    if retried_path is not None and any(left_null.values()):
        # Only rows that were tried and stayed null are remembered; a row whose store failed is tried again.
        save_retried(retried_path, dict(retried, **{row_id: cands_left for row_id, cands_left in left_null.items() if cands_left}))
    if not retargeted:
        return {}
    try:
        store(dict(retargeted))
    except Exception as exc:
        # The batch write is all-or-nothing: no row was retargeted, so none is reported as retargeted.
        for learning_id, slug in retargeted.items():
            log_event(events, {"event": "null_target_retry_store_failed", "learning_id": learning_id,
                               "improves": slug, "reason": str(exc)})
        return {}
    for learning_id, slug in retargeted.items():
        log_event(events, {"event": "null_target_retargeted", "learning_id": learning_id, "improves": slug})
    return retargeted


def owner_pass(rows, proposer, judge, skills_dir=SKILLS_DIR, max_rows=config.NULL_TARGET_RETRY_MAX_ROWS,
               retried_path=None, pmap=None):
    """Owner pass over untargeted rows: candidates come from the gate-class set (gate_candidates), a candidate in skills_run
    first. Returns {learning_id: slug} for rows whose absence anchor and judge both passed. Nothing is stored here, so the
    caller decides what a y writes. Cost bound as in retry_rows: at most max_rows rows are tried per pass, and with
    retried_path set a row that stayed unowned is skipped until its candidates change. pmap runs the model calls in parallel."""
    rows = [row for row in rows if is_null_target(row)]
    return retry_rows(rows, proposer, judge, store=lambda retargets: None, skills_dir=skills_dir, retried_path=retried_path,
                      max_rows=max_rows, candidate_fn=gate_candidates, pmap=pmap)
