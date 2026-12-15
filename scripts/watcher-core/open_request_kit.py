#!/usr/bin/env python3
"""Open requests handed from a clicked banner to a queue pane, shared by the watchers.

A click on a banner runs outside cmux, where the cmux socket refuses connections, so it
cannot open the workspace itself. It drops a request file in <state_dir>/open-requests
instead. The queue view (inside cmux) takes it within a second and opens it. Requests older
than MAX_AGE_SECONDS are dropped, so a click made while the pane was closed does not open
anything later.

  add(state_dir, selection)  queue a request; selection is a string ("" = oldest ready)
  take(state_dir)            selections of fresh requests, oldest first; every request
                             file is removed, fresh or stale
"""
import os
import time
import uuid

MAX_AGE_SECONDS = 600


def requests_dir(state_dir):
    return os.path.join(state_dir, "open-requests")


def add(state_dir, selection="", now=None):
    d = requests_dir(state_dir)
    os.makedirs(d, exist_ok=True)
    now = time.time() if now is None else now
    name = f"{now:.3f}-{uuid.uuid4().hex[:8]}"
    tmp = os.path.join(d, "." + name)
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(str(selection))
    os.replace(tmp, os.path.join(d, name))  # atomic: take() never sees half a file
    return name


def take(state_dir, now=None):
    now = time.time() if now is None else now
    d = requests_dir(state_dir)
    try:
        names = sorted(n for n in os.listdir(d) if not n.startswith("."))
    except FileNotFoundError:
        return []
    out = []
    for name in names:
        path = os.path.join(d, name)
        try:
            with open(path, encoding="utf-8") as fh:
                selection = fh.read().strip()
            os.remove(path)
        except OSError:
            continue
        try:
            ts = float(name.split("-")[0])
        except ValueError:
            continue
        if now - ts <= MAX_AGE_SECONDS:
            out.append(selection)
    return out
