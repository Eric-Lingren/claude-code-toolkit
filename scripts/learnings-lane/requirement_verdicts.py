#!/usr/bin/env python3
"""requirement_verdicts.py: per-requirement validator verdicts for the learnings lane.

The validator (validator_prompt.md) returns one verdict per requirement of a learning:
  {"id": "<learning id>", "verdicts": [{"requirement_id", "verdict", "reason", "file_path", "quote", ...}]}
The verdict kind is a closed enum (KINDS). An unknown kind raises VerdictError; it never turns into stale.
already_present is evidence-gated: it needs a verbatim `quote` that ledger_checks.quote_in_text finds in the
file at file_path (check_already_present). Without that the claim is rejected by the script.
A flat legacy answer {"id", "verdict", ...} is read as the same verdict for every requirement of the row.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

ledger_checks = load_module("ledger_checks", HERE / "ledger_checks.py")

KINDS = ("valid", "partial", "already_present", "no_longer_relevant", "misrouted", "invalid", "no_applicable_target")


class VerdictError(ValueError):
    """Validator output that breaks the verdict contract."""


def normalize(row, res):
    """Per-requirement verdict dicts for `row` from validator output `res`. Raises VerdictError on any contract break."""
    reqs = [r["requirement_id"] for r in row.get("requirements") or []]
    if isinstance(res.get("verdicts"), list):
        items = res["verdicts"]
    elif "verdict" in res:
        items = [dict(res, requirement_id=rid) if rid else dict(res) for rid in (reqs or [None])]
    else:
        raise VerdictError(f"{row['id']}: validator output has no verdicts")
    out, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            raise VerdictError(f"{row['id']}: verdict entry is not an object")
        kind, rid = item.get("verdict"), item.get("requirement_id")
        if kind not in KINDS:
            raise VerdictError(f"{row['id']}: unknown verdict kind {kind!r} (allowed: {', '.join(KINDS)})")
        if reqs and rid not in reqs:
            raise VerdictError(f"{row['id']}: verdict for unknown requirement_id {rid!r}")
        if rid in seen:
            raise VerdictError(f"{row['id']}: duplicate verdict for requirement_id {rid!r}")
        seen.add(rid)
        out.append(item)
    missing = [r for r in reqs if r not in seen]
    if missing:
        raise VerdictError(f"{row['id']}: no verdict for requirement_id {', '.join(missing)}")
    return out


def check_already_present(verdict):
    """{ok, reason}: the verdict's quote must be non-empty and appear verbatim in the file at its file_path."""
    quote, fp = verdict.get("quote"), verdict.get("file_path")
    if not isinstance(quote, str) or not quote.strip():
        return {"ok": False, "reason": "already_present needs a verbatim quote"}
    if not fp:
        return {"ok": False, "reason": "already_present needs a file_path"}
    try:
        text = Path(fp).expanduser().read_text()
    except OSError as e:
        return {"ok": False, "reason": f"cannot read {fp}: {e}"}
    if not ledger_checks.quote_in_text(quote, text)["ok"]:
        return {"ok": False, "reason": f"quote not found in {fp}"}
    return {"ok": True, "reason": "quote found"}
