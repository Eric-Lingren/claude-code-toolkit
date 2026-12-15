#!/usr/bin/env python3
"""Process identity helper for run supervision: a pid's start time, so a recorded pid that
the OS has since reused for another process is never mistaken for the original worker."""
import os
import subprocess


def process_start_time(pid):
    """Stable start-time string of a live pid (`ps -o lstart=`), or None if it is gone."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True,
                             text=True, timeout=5, env={**os.environ, "LC_ALL": "C"}).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return " ".join(out.split()) or None
