#!/usr/bin/env python3
"""Event names and log for the pr-revise watcher, on the shared core's EventLog.

This is the one place the watcher's event names are written. Later tasks (alerts) import the
constants from here instead of restating strings.

  started_with_uncommitted_work  the PR worktree was dirty when fixes began; a temporary detached
                                 copy was used instead
  edits_appeared_mid_run         uncommitted edits showed up before a fix commit; committing
                                 stopped and the remaining Fix items went to Ask
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "watcher-core"))
import config  # noqa: E402
import event_log  # noqa: E402

STARTED_WITH_UNCOMMITTED_WORK = "started_with_uncommitted_work"
EDITS_APPEARED_MID_RUN = "edits_appeared_mid_run"
# Run lifecycle written by the watcher entrypoint (watcher.py).
RUN_STARTED = "run_started"
RUN_WAITING = "run_waiting"          # comments arrived mid-run; they wait for the next round
RUN_DONE = "run_done"                # worker stopped at a validated packet
RUN_FAILED = "run_failed"            # worker failed, died silently or hit the time limit
RUN_CANCELLED = "run_cancelled"      # PR merged or closed
PACKET_DEAD = "packet_dead"          # unreviewed packet of a merged or closed PR
NOTIFY_ONLY = "notify_only"          # no policy entry or no local checkout: no run
PROBE_REFUSED = "probe_refused"      # hook probe has not passed: no runs
EVENT_TYPES = ("request_seen", STARTED_WITH_UNCOMMITTED_WORK, EDITS_APPEARED_MID_RUN,
               RUN_STARTED, RUN_WAITING, RUN_DONE, RUN_FAILED, RUN_CANCELLED, PACKET_DEAD,
               NOTIFY_ONLY, PROBE_REFUSED)

SPEC = event_log.EventSpec(
    event_types=EVENT_TYPES, states=("queued",), terminal=(),
    transitions={}, timestamp_fields={})


def _minutes_between(start, end):
    return (event_log.parse_ts(end) - event_log.parse_ts(start)).total_seconds() / 60


def log():
    return event_log.EventLog(config.EVENT_LOG, SPEC, _minutes_between)


def emit(etype, repo, pr, request_id, head_sha=None, data=None):
    """Append one event keyed by the run's request id. Returns the event."""
    event, _ = log().append(etype, repo, pr, request_id=request_id, head_sha=head_sha, data=data)
    return event
