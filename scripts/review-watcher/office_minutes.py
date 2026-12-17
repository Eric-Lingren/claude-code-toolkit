#!/usr/bin/env python3
"""Office-minute arithmetic for the review watcher.

Office minutes count only weekdays inside the config's office hours, in the
config's timezone. Also exposes the watcher's active-window check. The arithmetic
is the shared core's (active_hours.Schedule); this binds it to config.py.
"""
from zoneinfo import ZoneInfo

import config
from active_hours import Schedule

TZ = ZoneInfo(config.TIMEZONE)


def schedule():
    """The review watcher's hours, read from config on every call."""
    return Schedule(
        tz=TZ, weekdays=config.WEEKDAYS,
        office_start=config.OFFICE_HOURS_START, office_end=config.OFFICE_HOURS_END,
        active_start=config.ACTIVE_WINDOW_START, active_end=config.ACTIVE_WINDOW_END,
        active_weekdays=config.ACTIVE_WEEKDAYS,
    )


def office_minutes(start, end):
    """Whole office minutes between two aware datetimes (0 if end <= start)."""
    return schedule().office_minutes(start, end)


def in_active_window(now):
    """True when `now` is inside the watcher's active window."""
    return schedule().in_active_window(now)
