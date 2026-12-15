#!/usr/bin/env python3
"""Open requests handed from a clicked review banner to the Review Queue pane.

Thin wrapper over watcher-core/open_request_kit.py bound to this watcher's STATE_DIR
(see the kit for the mechanism and why a click cannot open the workspace itself).

  add(pr)     queue a request; pr is a PR number, or None for the oldest ready review
  take()      selections of fresh requests, oldest first ("" = oldest ready review);
              every request file is removed, fresh or stale
"""
import config  # first: puts the shared core on sys.path
import open_request_kit  # noqa: E402

MAX_AGE_SECONDS = open_request_kit.MAX_AGE_SECONDS


def requests_dir():
    return open_request_kit.requests_dir(config.STATE_DIR)


def add(pr=None, now=None):
    return open_request_kit.add(config.STATE_DIR, "" if pr is None else int(pr), now=now)


def take(now=None):
    return open_request_kit.take(config.STATE_DIR, now=now)
