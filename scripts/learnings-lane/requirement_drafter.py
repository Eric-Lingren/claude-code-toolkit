#!/usr/bin/env python3
"""requirement_drafter.py: typed, one-requirement-at-a-time drafter for the learnings lane.

What: replaces the raw-diff drafter. A requirement gets exactly one typed result from a closed set (OUTCOMES):
  edit            {"outcome": "edit", "old_text", "new_text"}: a script requires old_text to occur exactly once in the
                  file as it stands now (ledger_checks.old_text_matches_once), then applies it.
  already_present {"outcome": "already_present", "quote"}: a script confirms the quote verbatim in the file.
  cannot_do       {"outcome": "cannot_do", "reason"}: reason must be in config.CANNOT_DO_REASONS.
  Malformed, missing or unknown output is a failure (status not_done), never a silent pass.
Sequence: draft_file() takes the requirements for ONE file and drafts them one after another; each draft sees the file
  as already edited by the earlier ones. Files are independent, so the caller may run draft_file() for different
  files in parallel. Drafting several requirements of one file in parallel against the same base
  made later diffs fail to anchor (diff_did_not_apply).
Retry: a bad old_text match (0 or 2+) is sent back once (config.DRAFT_MATCH_RETRIES) with the script's error, then the
  requirement is not_done. Every other bad result is not_done at once.
Result statuses (what draft_requirement returns): edit, already_present, cannot_do, not_done, each with "reason".
  edit also carries old_text, new_text and new_content; already_present carries quote.
The model call is injected: draft_fn(item, content, feedback) returns the raw answer text.
Repo-agnostic check: a shared target (a file under the shared root, LANE_SHARED_ROOT or ~/.dotfiles/claude-code-shared)
  states a rule without the source repo's names. repo_specific_terms() finds camelCase/PascalCase identifiers (component
  and variable names) that the learning's own text carries but the file does not yet hold, and that the edit's new_text
  adds. An edit that adds one is sent back once with the terms listed (same retry budget as a bad old_text match), then
  not_done ("repo_specific_terms"). Only prose files (.md) are checked, and a file outside the shared root (a repo-local
  target) is never checked.
Prompt: drafter_prompt.md next to this file; build_prompt() fills it. Model: config.DRAFTER_MODEL.
CLI: none.
"""
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", HERE / "config.py")
ledger_checks = load_module("ledger_checks", HERE / "ledger_checks.py")

DRAFTER_PROMPT = HERE / "drafter_prompt.md"
OUTCOMES = ("edit", "already_present", "cannot_do")
# A component or variable name: camelCase or PascalCase with at least one lower-to-upper step (SaveCell, saveCell).
# The lookahead needs a lowercase letter, so all-caps acronyms (JSON, API, README, HTTP2) do not match.
IDENTIFIER_RE = re.compile(r"\b(?=[A-Za-z0-9]*[a-z])[A-Za-z][a-z0-9]*[A-Z][A-Za-z0-9]*\b")
LEARNING_TEXT_FIELDS = ("problem", "why_missed", "lesson", "fix")


class _Retry(Exception):
    """A bad old_text match: worth one more try with the script's error."""


def fill(template, values):
    for k, v in values.items():
        template = template.replace("{" + k + "}", str(v))
    return template


def build_prompt(row, req, verdict, file_path, content, feedback=None):
    """Drafter prompt for one requirement. File content is filled last so braces in it are never re-expanded."""
    note = ""
    if verdict.get("verdict") == "partial":
        note = (f"\nExisting coverage is at line {verdict.get('existing_line')}. Extend that text. "
                f"Add only: {verdict.get('missing')}. Do not duplicate what is already there.\n")
    retry = (f"\nYour previous answer was rejected: {feedback}\nAnswer again, copying old_text exactly from the file above.\n"
             if feedback else "")
    prompt = fill(DRAFTER_PROMPT.read_text(), {
        "file_path": file_path, "id": row["id"], "problem": row.get("problem"), "lesson": row.get("lesson"),
        "fix": row.get("fix"), "requirement_id": (req or {}).get("requirement_id", "-"),
        "requirement_text": (req or {}).get("text") or row.get("fix") or row.get("lesson") or "",
        "partial_note": note, "retry_note": retry, "cannot_do_codes": ", ".join(config.CANNOT_DO_REASONS)})
    return prompt.replace("{file_content}", content)


def parse_result(text):
    """The answer as a dict, or None when it holds no JSON object."""
    if not isinstance(text, str):
        return None
    text = re.sub(r"^```[a-z]*\n|\n```\s*$", "", text.strip())
    for cand in (text, (re.search(r"\{.*\}", text, re.S) or [None])[0]):
        if not cand:
            continue
        try:
            out = json.loads(cand)
        except ValueError:
            continue
        if isinstance(out, dict):
            return out
    return None


def _str_field(res, key):
    val = res.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{res.get('outcome')} needs a non-empty string {key}")
    return val


def check_result(res, content):
    """Validated result dict for one drafter answer against the file's current content.

    Raises _Retry for a bad old_text match and ValueError for any other contract break.
    """
    if res is None:
        raise ValueError("drafter output is not a JSON object")
    outcome = res.get("outcome")
    if outcome not in OUTCOMES:
        raise ValueError(f"unknown outcome {outcome!r} (allowed: {', '.join(OUTCOMES)})")
    if outcome == "cannot_do":
        code = res.get("reason")
        if code not in config.CANNOT_DO_REASONS:
            raise ValueError(f"cannot_do reason {code!r} not in the closed set: {', '.join(config.CANNOT_DO_REASONS)}")
        return {"status": "cannot_do", "reason": code}
    if outcome == "already_present":
        quote = _str_field(res, "quote")
        check = ledger_checks.quote_in_text(quote, content)
        if not check["ok"]:
            raise ValueError("already_present quote not confirmed: " + check["reason"])
        return {"status": "already_present", "reason": "already_present", "quote": quote}
    old, new = _str_field(res, "old_text"), res.get("new_text")
    if not isinstance(new, str):
        raise ValueError("edit needs a string new_text")
    check = ledger_checks.old_text_matches_once(old, content)
    if not check["ok"] or old not in content:
        raise _Retry(check["reason"] if not check["ok"] else "old text differs from the file only in line endings")
    if new == old:
        raise ValueError("edit changes nothing (new_text equals old_text)")
    return {"status": "edit", "reason": "ok", "old_text": old, "new_text": new,
            "new_content": content.replace(old, new, 1)}


def shared_root():
    return Path(os.environ.get("LANE_SHARED_ROOT", "~/.dotfiles/claude-code-shared")).expanduser().resolve()


def is_shared_target(file_path):
    """True when file_path lies under the shared root; a path elsewhere is a repo-local target."""
    try:
        return Path(file_path).expanduser().resolve().is_relative_to(shared_root())
    except (OSError, ValueError, TypeError):
        return False


def learning_text(row, req):
    """All source text of one learning and requirement: its fields, the requirement text, the evidence quotes."""
    parts = [row.get(field) for field in LEARNING_TEXT_FIELDS]
    parts += [(req or {}).get("text"), (req or {}).get("source_quote")]
    parts += [ev.get("quote") for ev in row.get("evidence") or [] if isinstance(ev, dict)]
    return "\n".join(part for part in parts if isinstance(part, str))


def repo_specific_terms(item, content, new_text):
    """Sorted source-repo identifiers an edit adds to a shared prose file; [] when nothing to flag.

    item is (row, res) as validator_stage hands it over; any other shape, a non-.md file or a repo-local target is
    never flagged. A term counts when the learning's text carries it, the file does not already hold it, and new_text
    adds it."""
    if not (isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], dict) and isinstance(item[1], dict)):
        return []
    row, res = item
    file_path = res.get("file_path")
    if not file_path or Path(file_path).suffix != ".md" or not is_shared_target(file_path):
        return []
    source_terms = set(IDENTIFIER_RE.findall(learning_text(row, res)))
    held = set(IDENTIFIER_RE.findall(content))
    return sorted((source_terms - held) & set(IDENTIFIER_RE.findall(new_text)))


def draft_requirement(draft_fn, item, content):
    """One requirement against the file text as it stands. Always returns a result dict; never raises on bad output."""
    feedback = None
    for attempt in range(config.DRAFT_MATCH_RETRIES + 1):
        try:
            result = check_result(parse_result(draft_fn(item, content, feedback)), content)
            terms = repo_specific_terms(item, content, result["new_text"]) if result["status"] == "edit" else []
            if terms:
                raise _Retry("repo_specific_terms: the edit names the source repo's " + ", ".join(terms)
                             + ". State the rule repo-agnostic: keep the pattern, drop those names.")
            return result
        except _Retry as e:
            feedback = str(e)
            if attempt >= config.DRAFT_MATCH_RETRIES:
                reason = feedback if feedback.startswith("repo_specific_terms") else f"old_text_no_unique_match: {feedback}"
                return {"status": "not_done", "reason": reason}
        except ValueError as e:
            return {"status": "not_done", "reason": f"bad_drafter_output: {e}"}
    return {"status": "not_done", "reason": "no_valid_drafter_result"}


def draft_file(draft_fn, content, items):
    """Draft `items` (one file's requirements) in order. Returns ([(item, result)], final_content).

    Each draft sees `content` as edited by the earlier edits. A requirement that is not_done leaves the content alone.
    """
    out = []
    for item in items:
        res = draft_requirement(draft_fn, item, content)
        if res["status"] == "edit":
            content = res["new_content"]
        out.append((item, res))
    return out, content
