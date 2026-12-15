#!/usr/bin/env python3
"""kickoff.py - print one ready-to-paste kickoff prompt per ticketed slice.

  kickoff.py --slices-file docs/slices/<seed-name>.json

Slices without a ticket_url print nothing. Ticket ids come from ticket_url:
a GitHub issue becomes #N, a Linear issue becomes its key (ENG-12). Siblings
are named the same way, falling back to the slice id when not yet ticketed.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ticket_ids import ticket_id  # noqa: E402

SEPARATOR = "\n---\n\n"


def prompt_for(doc, item):
    me = ticket_id(item["ticket_url"], item["id"])
    siblings = [other for other in doc["slices"] if other["id"] != item["id"]]
    names = ", ".join(ticket_id(other.get("ticket_url"), other["id"]) for other in siblings)
    if names:
        out_of_scope = f"Work listed under Out of scope belongs to the sibling tickets ({names})."
    else:
        out_of_scope = "Work listed under Out of scope belongs to the named sibling tickets."
    return "\n".join([
        f"/grill-me {me}",
        "",
        "This ticket's acceptance criteria are the scope. The parent was already grilled and split, "
        "so do not re-open that.",
        "Respect the size budget in the ticket.",
        out_of_scope,
        "Raise red flags, or anything that would push past the budget, now.",
        "Otherwise move straight to generating a seed.",
    ])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slices-file", required=True)
    args = parser.parse_args(argv)
    doc = json.loads(Path(args.slices_file).read_text())
    prompts = [prompt_for(doc, item) for item in doc["slices"] if item.get("ticket_url")]
    if prompts:
        print(SEPARATOR.join(prompts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
