#!/usr/bin/env python3
"""exit_bar.py: the exit bar, a count of consecutive clean merged PRs.

What: the count restarts at zero with the new pipeline (config.EXIT_BAR_PIPELINE is the marker; the file stores the
  marker it was written under, and a file written under any other marker counts as empty). The bar is
  config.EXIT_BAR_TARGET clean PRs; the old count and the lowered 5-PR bar are not kept.
  A merged PR is clean only when every learning in it still has its stored quote (applied_quote) present at the
  merged sha, as lane_writeback checks. A PR that is not clean resets the count to zero.
  record(pr, clean) is idempotent per PR number. State: config.EXIT_BAR_FILE in the lane state dir (local).
  count() / target() / render_line() read it; lane_status prints render_line().
Who: lane_writeback (record, once per merged PR), lane_status (render_line). Never raises from record's callers'
  point of view: record returns a warning string on failure.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("lane_config", HERE / "config.py")


def _path():
    return Path(config.state_dir()) / config.EXIT_BAR_FILE


def _load():
    """The recorded PRs [{pr, clean}] under the current marker; empty for a missing, bad or other-marker file."""
    try:
        data = json.loads(_path().read_text())
        if data.get("marker") != config.EXIT_BAR_PIPELINE:
            return []
        return [e for e in data.get("prs") or [] if isinstance(e, dict)]
    except (OSError, ValueError, AttributeError):
        return []


def count():
    """Consecutive clean PRs, newest backwards, stopping at the first unclean one."""
    n = 0
    for e in reversed(_load()):
        if not e.get("clean"):
            break
        n += 1
    return n


def target():
    return config.EXIT_BAR_TARGET


def record(pr, clean):
    """Record one merged PR's verdict (first verdict for a PR number wins). Returns a warning string or None."""
    try:
        prs = _load()
        if any(str(e.get("pr")) == str(pr) for e in prs):
            return None
        prs.append({"pr": pr, "clean": bool(clean)})
        config.write_private_atomic(_path(), json.dumps({"marker": config.EXIT_BAR_PIPELINE, "prs": prs}, indent=2) + "\n")
    except Exception as e:  # noqa: BLE001 - the bar is a report; never fail a write-back over it
        return f"exit bar not recorded: {e}"
    return None


def render_line():
    return f"exit bar: {count()}/{target()} clean PRs"
