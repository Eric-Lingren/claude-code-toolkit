#!/usr/bin/env python3
"""Append-only JSONL event log and queue-state reducer for the review watcher.

Shared substrate: the poller, worker, watcher tick and alerts all write events
here and read queue state from here. Paths and limits come from config.py. The
log, reducer and command line are the shared core's (watcher-core/event_log.py);
this file is the review watcher's vocabulary for them: its event types, queue
states and which event moves a request into which state.

Runs are keyed per review-request event (request_id), never by head commit: two
requests on the same PR and the same head sha are two separate queue entries.

Event line: {"ts", "type", "repo", "pr", "request_id", "head_sha"?, "data": {}}

CLI
  events.py append TYPE --repo R --pr N [--request-id ID] [--head-sha SHA]
                        [--ts ISO] [--tool NAME] [--reason TEXT] [--data JSON]
      Appends one event and prints the request id. request_seen without
      --request-id gets a generated id; a request_seen whose id already exists is
      a no-op ("exists"), so pollers can re-report the same request safely.
      Other event types without --request-id attach to the latest request for
      that PR (exit 1 if there is none).
  events.py state [--repo R] [--pr N] [--state S] [--now ISO] [--json] [--write]
      Reduces the log to one entry per request: queued, running, ready,
      reminded, approved, plus terminal posted/failed/dismissed (dismissed: a
      ready review retired by `reviews.sh rerun`, no failure banner). wait_office_minutes runs
      from the request to now, or to the terminal event for posted/failed.
  events.py log-path     print the event log path from config.
"""
import sys

import config  # first: puts the shared core on sys.path
import event_log  # noqa: E402
from event_log import now_iso, parse_ts  # noqa: E402,F401
from office_minutes import office_minutes  # noqa: E402

EVENT_TYPES = (
    "request_seen", "review_started", "review_ready", "reminded",
    "approved", "posted", "failed", "dismissed", "tool_denied",
    # System event, no queue effect: written with --repo _system --pr 0
    # --request-id cmux-probe. The reducer skips it (no request_seen for that id).
    "cmux_probe",
)
STATES = ("queued", "running", "ready", "reminded", "approved", "posted", "failed",
          "dismissed")
TERMINAL = ("posted", "failed", "dismissed")
SPEC = event_log.EventSpec(
    event_types=EVENT_TYPES, states=STATES, terminal=TERMINAL,
    # event type -> queue state it moves a request into
    transitions={
        "request_seen": "queued",
        "review_started": "running",
        "review_ready": "ready",
        "reminded": "reminded",
        "approved": "approved",
        "posted": "posted",
        "failed": "failed",
        "dismissed": "dismissed",
    },
    timestamp_fields={
        "review_started": "started_at", "review_ready": "ready_at",
        "reminded": "reminded_at", "approved": "approved_at",
        "posted": "posted_at", "failed": "failed_at", "dismissed": "dismissed_at",
    },
    request_event="request_seen", initial_state="queued",
    counters={"tool_denied": "denied_tool_calls"},
    reasons={"failed": "failed_reason"},
)


def log(path=None):
    """The review watcher's event log (config's path unless one is given)."""
    return event_log.EventLog(path or config.EVENT_LOG_PATH, SPEC, office_minutes)


def read(path=None):
    """All events in file order. Missing log reads as empty."""
    return log(path).read()


def append(etype, repo, pr, request_id=None, head_sha=None, ts=None, data=None, path=None):
    """Append one event. Returns (event, created).

    request_seen with an existing request_id is not written (created=False).
    Other types without request_id attach to the latest request for the PR;
    ValueError if the PR has none.
    """
    return log(path).append(etype, repo, pr, request_id, head_sha, ts, data)


def reduce_events(events, now=None):
    """Derive one queue entry per request_id. `now` is an aware datetime."""
    return log().reduce(events, now)


def main(argv=None):
    return event_log.run_cli(argv, log(), config.STATE_PATH,
                             "Review watcher event log and queue state", "events.py")


if __name__ == "__main__":
    sys.exit(main())
