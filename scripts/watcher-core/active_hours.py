#!/usr/bin/env python3
"""Office-hours arithmetic, the active window and the manual after-hours window.

Schedule(tz, weekdays, office_start, office_end, active_start, active_end) answers two
questions for any watcher:
  office_minutes(start, end)  whole office minutes between two aware datetimes: only
                              weekdays, only inside office hours, in tz (0 if end <= start)
  in_active_window(now)       True when now is inside the active window on an active day

Outside the active window a watcher tick is a silent no-op, so a manual command (a
rerun typed at night) would sit queued until morning. It opens a manual window instead:
an ISO timestamp in <state_dir>/manual-until (now + minutes); while it is in the future
the watcher ticks as if in hours. Opening again only ever extends the window.
"""
import os
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from event_log import parse_ts

MANUAL_FILE = "manual-until"


@dataclass(frozen=True)
class Schedule:
    tz: ZoneInfo
    weekdays: tuple
    office_start: time
    office_end: time
    active_start: time
    active_end: time
    # Days the active window applies to; None means the same days as `weekdays`.
    active_weekdays: tuple | None = None

    def _at(self, day, t):
        return datetime.combine(day, t, tzinfo=self.tz)

    def office_minutes(self, start, end):
        start, end = start.astimezone(self.tz), end.astimezone(self.tz)
        if end <= start:
            return 0
        total = timedelta()
        day = start.date()
        while day <= end.date():
            if day.weekday() in self.weekdays:
                lo = max(start, self._at(day, self.office_start))
                hi = min(end, self._at(day, self.office_end))
                if hi > lo:
                    total += hi - lo
            day += timedelta(days=1)
        return int(total.total_seconds() // 60)

    def in_active_window(self, now):
        now = now.astimezone(self.tz)
        days = self.weekdays if self.active_weekdays is None else self.active_weekdays
        if now.weekday() not in days:
            return False
        return self.active_start <= now.time() < self.active_end


# --- manual window -----------------------------------------------------------


def manual_path(state_dir):
    return os.path.join(state_dir, MANUAL_FILE)


def manual_until(state_dir):
    """The window's end as a datetime, or None when never opened or unreadable."""
    try:
        with open(manual_path(state_dir), encoding="utf-8") as fh:
            return parse_ts(fh.read().strip())
    except (OSError, ValueError):
        return None


def manual_is_open(state_dir, at):
    end = manual_until(state_dir)
    return end is not None and at < end


def manual_extend(state_dir, now, minutes):
    """Keep the watcher on until now + minutes (never shortening). Returns the end."""
    end = now + timedelta(minutes=minutes)
    current = manual_until(state_dir)
    if current is not None and current > end:
        return current
    os.makedirs(state_dir, exist_ok=True)
    tmp = manual_path(state_dir) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(end.isoformat())
    os.replace(tmp, manual_path(state_dir))
    return end
