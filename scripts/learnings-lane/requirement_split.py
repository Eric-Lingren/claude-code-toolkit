#!/usr/bin/env python3
"""requirement_split.py: learnings-lane step that splits a learning into requirements.

What: runs before a learning is validated and drafted. split_rows(rows, splitter, checker, store, events)
  gives every row a stored requirements list and returns only the rows that have one.
  - A row that already has requirements is reused: no splitter or checker call.
  - Source is the row's fix; a row with no fix splits from its lesson (requirements_source "lesson").
  - splitter(request) returns {"requirements": [{requirement_id, text, source_quote}]}. The script checks the shape,
    that every source_quote is verbatim in the source, and that the quotes cover the source apart from connector
    words (ledger_checks). It never trusts the model for those.
  - checker(request) returns {"ok", "lumped", "no_concrete_ask", "reason"} and rules only on lumped asks and, for a
    lesson, on whether it holds a concrete ask.
  - A bad split gets one re-split (SPLIT_ATTEMPTS = 2 in all, errors fed back). A second failure, or a lesson with
    no concrete ask (no re-split: the text will not change), sends the learning to needs-human-review through
    update-learning.py. A bad split is never stored.
  - A good split is written once through update-learning.py (--requirements, --requirements-source).
  Prompts: requirement_splitter_prompt.md and split_checker_prompt.md next to this file. Models: config
  SPLITTER_MODEL and SPLIT_CHECKER_MODEL.
CLI: none.
"""
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", HERE / "config.py")
ledger_checks = load_module("ledger_checks", HERE / "ledger_checks.py")

UPDATE_LEARNING = HERE.parent / "learning" / "update-learning.py"
SPLITTER_PROMPT = HERE / "requirement_splitter_prompt.md"
CHECKER_PROMPT = HERE / "split_checker_prompt.md"
SPLIT_ATTEMPTS = 2
REVIEW_STATUS = "needs-human-review"


def source_of(row):
    """(field, text): the fix when the row has one, else the lesson."""
    fix = row.get("fix")
    if isinstance(fix, str) and fix.strip():
        return "fix", fix
    return "lesson", row.get("lesson") or ""


def shape_errors(out):
    reqs = out.get("requirements") if isinstance(out, dict) else None
    if not isinstance(reqs, list) or not reqs:
        return ["requirements must be a non-empty list"]
    errs, seen = [], set()
    for n, r in enumerate(reqs):
        if not isinstance(r, dict) or set(r) != {"requirement_id", "text", "source_quote"}:
            errs.append(f"requirements[{n}] must have exactly requirement_id, text, source_quote")
            continue
        for k in r:
            if not isinstance(r[k], str) or not r[k].strip():
                errs.append(f"requirements[{n}].{k} missing or empty")
        if r["requirement_id"] in seen:
            errs.append(f"duplicate requirement_id {r['requirement_id']}")
        seen.add(r["requirement_id"])
    return errs


def script_errors(out, source):
    """Deterministic checks: shape, every quote verbatim in source, quotes cover source."""
    errs = shape_errors(out)
    if errs:
        return errs
    quotes = [r["source_quote"] for r in out["requirements"]]
    for r in out["requirements"]:
        res = ledger_checks.quote_in_text(r["source_quote"], source)
        if not res["ok"]:
            errs.append(f"{r['requirement_id']}: {res['reason']}: {r['source_quote']!r}")
    if errs:
        return errs
    cover = ledger_checks.quotes_cover_source(quotes, source)
    return [] if cover["ok"] else [cover["reason"]]


def log_event(events, event):
    if not events:
        return
    path = Path(events)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps(dict(event, ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))) + "\n")


def make_store(learnings_path):
    """Writer that goes through update-learning.py against the learnings file's directory."""
    import os
    env = dict(os.environ, LOG_LEARNING_DEST=str(Path(learnings_path).parent))

    def store(learning_id, requirements=None, source=None, status=None):
        args = [sys.executable, str(UPDATE_LEARNING), "--id", learning_id]
        if requirements is not None:
            args += ["--requirements", json.dumps(requirements), "--requirements-source", source]
        if status:
            args += ["--status", status]
        p = subprocess.run(args, capture_output=True, text=True, env=env, check=False)
        if p.returncode:
            raise RuntimeError(f"update-learning failed for {learning_id}: {(p.stderr or p.stdout).strip()[-300:]}")
    return store


def split_one(row, splitter, checker):
    """(requirements, source_field, None) for a good split, else (None, source_field, reason)."""
    field, source = source_of(row)
    if not source.strip():
        return None, field, "no fix or lesson text to split"
    errs, reason = [], "bad split"
    for _attempt in range(SPLIT_ATTEMPTS):
        req = {"id": row["id"], "source_field": field, "source": source}
        if errs:
            req["errors"] = errs
        out = splitter(req)
        if field == "lesson" and isinstance(out, dict) and out.get("requirements") == []:
            return None, field, "lesson has no concrete ask"
        errs = script_errors(out, source)
        if errs:
            reason = "; ".join(errs)
            continue
        verdict = checker({"id": row["id"], "source_field": field, "source": source,
                           "requirements": out["requirements"]})
        verdict = verdict if isinstance(verdict, dict) else {}
        if field == "lesson" and verdict.get("no_concrete_ask"):
            return None, field, "lesson has no concrete ask"
        if verdict.get("ok") is True:
            return out["requirements"], field, None
        lumped = verdict.get("lumped") or []
        reason = verdict.get("reason") or "split-checker rejected the split"
        errs = [f"split-checker: {reason}" + (f" (lumped: {', '.join(lumped)})" if lumped else "")]
    return None, field, reason


def split_rows(rows, splitter, checker, store, events=None, map_fn=map):
    """Rows that carry requirements after this step, in input order; others went to needs-human-review.
    map_fn runs the model calls (ordered map, e.g. validator_stage.pmap); results are stored and logged in input order."""
    todo = [row for row in rows if not row.get("requirements")]
    results = iter(list(map_fn(lambda row: split_one(row, splitter, checker), todo)))
    kept = []
    for row in rows:
        if row.get("requirements"):
            kept.append(row)
            continue
        reqs, field, reason = next(results)
        if reqs is None:
            store(row["id"], status=REVIEW_STATUS)
            log_event(events, {"event": "split_needs_human_review", "learning_id": row["id"], "reason": reason})
            continue
        store(row["id"], requirements=reqs, source=field)
        log_event(events, {"event": "split_stored", "learning_id": row["id"], "source": field, "count": len(reqs)})
        kept.append(dict(row, requirements=reqs, requirements_source=field))
    return kept
