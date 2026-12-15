"""Resource gate for the skill-regression watcher.

Two checks only: the 5-minute load average is under MAX_LOAD_FRACTION of the CPU cores, and the
battery is at MIN_BATTERY_PERCENT or more, or charging. Nothing else gates a run.
Inputs are a plain dict {"load5", "cores", "battery_percent", "charging"} so tests inject them.
"""
import os
import re
import subprocess

import config


def read_inputs():
    """Real machine readings. No battery (desktop) counts as charging."""
    percent, charging = 100, True
    try:
        out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=10).stdout
        m = re.search(r"(\d+)%", out)
        if m:
            percent = int(m.group(1))
            charging = "discharging" not in out
    except (OSError, subprocess.SubprocessError):
        pass
    return {"load5": os.getloadavg()[1], "cores": os.cpu_count() or 1,
            "battery_percent": percent, "charging": charging}


def check(inputs):
    """(ok, reasons) where reasons lists each failed check."""
    reasons = []
    if inputs["load5"] >= inputs["cores"] * config.MAX_LOAD_FRACTION:
        reasons.append("load")
    if inputs["battery_percent"] < config.MIN_BATTERY_PERCENT and not inputs["charging"]:
        reasons.append("battery")
    return (not reasons), reasons
