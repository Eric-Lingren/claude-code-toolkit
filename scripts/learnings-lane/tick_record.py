#!/usr/bin/env python3
"""tick_record.py: the lane state dir and the digest log a human reads later.

What: state_dir() is the lane state dir (config.state_dir(); local, never committed). append_digest(path, lines)
  appends lines, each prefixed with a UTC timestamp, to a digest log (config.DIGEST_LOG_FILE in that dir) and trims
  the file to its newest whole lines so it stays under config.DIGEST_LOG_MAX_BYTES. lane_status's metrics line is
  the writer.
"""
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("lane_config", HERE / "config.py")


def state_dir():
    """The lane state dir as a Path; precedence lives in config.state_dir()."""
    return Path(config.state_dir())


def now_ts():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def append_digest(path, lines, max_bytes=None, now=None):
    """Append timestamped lines to path, then trim to the newest whole lines within max_bytes."""
    max_bytes = max_bytes or config.DIGEST_LOG_MAX_BYTES
    now = now or now_ts()
    path = Path(path)
    new = "".join(f"{now} {part}\n" for line in lines for part in (str(line).splitlines() or [""]))
    old = path.read_bytes() if path.exists() and not path.is_symlink() else b""
    data = old + new.encode()
    if len(data) > max_bytes:
        cut = len(data) - max_bytes
        tail = data[cut:]
        if data[cut - 1:cut] != b"\n":  # the cut landed mid-line: drop the partial first line
            nl = tail.find(b"\n")
            tail = tail[nl + 1:] if nl >= 0 else b""
        data = tail
    config.write_private_atomic(path, data)  # 0600; an older looser file is replaced, a symlink is never written through
