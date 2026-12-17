"""Hours constants shared by every watcher config (one copy, not one per watcher).

Kept out of watcher-core, which names no concrete zones or paths.
"""
import os
from datetime import time

TIMEZONE = "America/Los_Angeles"
# Office hours used to measure waits for reminders (WEEKDAYS only, local to TIMEZONE).
OFFICE_HOURS_START = time(9, 0)
OFFICE_HOURS_END = time(18, 0)
WEEKDAYS = (0, 1, 2, 3, 4)  # Monday=0
# Watcher polls and starts work only inside this window (ACTIVE_WEEKDAYS, local to TIMEZONE).
# Always on: every day, all day. WATCHER_BUSINESS_HOURS_ONLY=1 restores the old
# weekdays 08:50-18:00 gate (the tests use it to exercise the out-of-hours path).
if os.environ.get("WATCHER_BUSINESS_HOURS_ONLY") == "1":
    ACTIVE_WINDOW_START = time(8, 50)
    ACTIVE_WINDOW_END = time(18, 0)
    ACTIVE_WEEKDAYS = WEEKDAYS
else:
    ACTIVE_WINDOW_START = time.min
    ACTIVE_WINDOW_END = time.max
    ACTIVE_WEEKDAYS = (0, 1, 2, 3, 4, 5, 6)
# A manual command outside the window keeps the watcher ticking this long.
MANUAL_RUN_MINUTES = 90
