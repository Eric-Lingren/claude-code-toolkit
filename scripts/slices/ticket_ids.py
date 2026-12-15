#!/usr/bin/env python3
"""ticket_ids.py - the one rule for turning a ticket URL into a ticket id."""
import re


def ticket_id(url, fallback=None):
    """'#12' for a GitHub issue or pull URL, 'ENG-12' for a Linear one, else fallback.

    Query strings, fragments and Linear title slugs are ignored.
    """
    if url:
        match = re.search(r"/(?:issues|pull)/(\d+)", url)
        if match:
            return f"#{match.group(1)}"
        match = re.search(r"/issue/([A-Za-z][A-Za-z0-9]*-\d+)", url)
        if match:
            return match.group(1)
    return fallback
