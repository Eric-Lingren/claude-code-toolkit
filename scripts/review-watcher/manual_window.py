#!/usr/bin/env python3
"""After-hours window opened by a manual command (review-rerun).

Outside ACTIVE_WINDOW the watcher tick is a silent no-op, so a rerun typed at
night would sit queued until morning. A manual command writes an ISO timestamp
to STATE_DIR/manual-until (now + MANUAL_RUN_MINUTES); while it is in the future
the watcher ticks as if in office hours, so the run starts, its banner fires and
it is supervised. Opening again only ever extends the window.

The window itself is the shared core's (active_hours); this binds it to config.py.
"""
import config  # first: puts the shared core on sys.path
import active_hours  # noqa: E402


def path():
    return active_hours.manual_path(config.STATE_DIR)


def until():
    """The window's end as a datetime, or None when it was never opened or is unreadable."""
    return active_hours.manual_until(config.STATE_DIR)


def is_open(at):
    return active_hours.manual_is_open(config.STATE_DIR, at)


def extend(now):
    """Keep the watcher on until now + MANUAL_RUN_MINUTES. Returns the end."""
    return active_hours.manual_extend(config.STATE_DIR, now, config.MANUAL_RUN_MINUTES)
