"""Hours constants shared by every watcher config (one copy, not one per watcher).

Kept out of watcher-core, which names no concrete zones or paths.
"""
from datetime import time

TIMEZONE = "America/Los_Angeles"
# Watcher polls and starts work only inside this window (weekdays, local to TIMEZONE).
ACTIVE_WINDOW_START = time(8, 50)
ACTIVE_WINDOW_END = time(18, 0)
# Office hours used to measure waits (weekdays, local to TIMEZONE).
OFFICE_HOURS_START = time(9, 0)
OFFICE_HOURS_END = time(18, 0)
WEEKDAYS = (0, 1, 2, 3, 4)  # Monday=0
# A manual command outside the window keeps the watcher ticking this long.
MANUAL_RUN_MINUTES = 90
