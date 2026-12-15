#!/usr/bin/env python3
"""Build a `create` ticket request (slice-ticket-request-schema) for one slice.

  ticket_request.py --slices FILE --slice S2 [--seed FILE] [--criteria FILE]
                    [--parent ID] [--ids FILE]

--seed      seed JSON; its evidence/problem_statement gives the Why (first 2 sentences)
            and, for a one-slice file, its success_metrics give the criteria.
--criteria  JSON {"S1": ["criterion", ...]}: each slice's share of acceptance criteria.
            Without it, criteria fall back to the slice's own change sentences.
--parent    parent ticket id (defaults to slices parent_ticket.id, else null).
--ids       JSON {"S1": "ENG-1"}: ticket ids for slices; falls back to the slice id.

The body leaves out the seed path, slice spec JSON, scorer explanations and kickoff prompt.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from stamp_line import render_size_budget  # noqa: E402


WHY_SENTENCES = 2
# A period closing one of these does not end a sentence.
SENTENCE_END = r"(?<=[.!?])(?<!e\.g\.)(?<!i\.e\.)(?<!vs\.)(?<!cf\.)\s+"


def sentences(text: str) -> list[str]:
    return [part.strip() for part in re.split(SENTENCE_END, text.strip()) if part.strip()]


def _why(seed: dict | None, slice_: dict) -> str:
    src = ""
    if seed:
        src = seed.get("evidence") or seed.get("problem_statement") or seed.get("summary") or ""
    return (" ".join(sentences(src)[:WHY_SENTENCES])
            or " ".join(sentences(slice_["change"])[:WHY_SENTENCES]))


def _criteria(slices_doc: dict, slice_: dict, seed: dict | None, shares: dict | None) -> list[str]:
    if shares and slice_["id"] in shares:
        return list(shares[slice_["id"]])
    if seed and len(slices_doc["slices"]) == 1 and seed.get("success_metrics"):
        return list(seed["success_metrics"])
    return sentences(slice_["change"])


def build_request(slices_doc: dict, slice_id: str, *, seed: dict | None = None,
                  shares: dict | None = None, parent: str | None = None,
                  ids: dict | None = None) -> dict:
    by_id = {item["id"]: item for item in slices_doc["slices"]}
    if slice_id not in by_id:
        raise KeyError(f"unknown slice {slice_id}")
    current = by_id[slice_id]
    ids = ids or {}

    def ref(sid: str) -> str:
        return ids.get(sid) or sid

    if parent is None and slices_doc.get("parent_ticket"):
        parent = slices_doc["parent_ticket"]["id"]
    blocked_by = [ref(dep) for dep in current["depends_on"]]
    siblings = [other for other in slices_doc["slices"] if other["id"] != slice_id]
    size = render_size_budget(current["band"], current["est_code_lines"], current["predicted_flags"])
    lines = ["## Why", _why(seed, current), "", "## Acceptance criteria"]
    lines += [f"- {criterion}" for criterion in _criteria(slices_doc, current, seed, shares)]
    lines += ["", size, "", "## Out of scope"]
    lines += [f"- {ref(other['id'])}: {other['title']}" for other in siblings] or ["- Nothing else is split out."]
    links = []
    if parent:
        links.append(f"- Parent: {parent}")
    links += [f"- Blocked by: {blocker}" for blocker in blocked_by]
    if links:
        lines += ["", "## Links"] + links
    return {"op": "create", "title": current["title"], "body": "\n".join(lines) + "\n",
            "parent": parent, "blocked_by": blocked_by}


def _load(path: str | None):
    if not path:
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--slices", required=True)
    parser.add_argument("--slice", required=True)
    parser.add_argument("--seed")
    parser.add_argument("--criteria")
    parser.add_argument("--parent")
    parser.add_argument("--ids")
    args = parser.parse_args(argv)
    try:
        req = build_request(_load(args.slices), args.slice, seed=_load(args.seed),
                            shares=_load(args.criteria), parent=args.parent, ids=_load(args.ids))
    except KeyError as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(json.dumps(req, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
