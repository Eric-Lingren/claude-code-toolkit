#!/usr/bin/env python3
"""Shared author classification for GitHub-polling watchers."""


def is_bot(login, typ=None):
    """True when a GitHub account is a bot: type "Bot" or a login ending in "[bot]"."""
    return typ == "Bot" or (login or "").endswith("[bot]")
