#!/usr/bin/env python3
"""Append-only JSONL event log and queue-state reducer, shared by the watchers.

A watcher describes its events with an EventSpec (types, states, which event moves a
request into which state, which are terminal) and points an EventLog at its log path.
Nothing here names a concrete watcher: the poller, worker, tick and alerts of each
watcher write events through its own EventLog and read queue state from it.

Runs are keyed per request event (request_id), never by head commit: two requests on
the same PR and the same head sha are two separate queue entries.

Event line: {"ts", "type", "repo", "pr", "request_id", "head_sha"?, "data": {}}

EventLog(path, spec, minutes_between)
  read()        all events in file order; a missing log reads as empty
  append(...)   one event, under an exclusive file lock; returns (event, created)
  reduce(...)   one queue entry per request_id; wait runs from the request to now, or to
                the terminal event, measured by minutes_between(start, end)

run_cli(argv, ...) is the shared command line (append / state / log-path); a watcher's
own events.py wraps it with its log, spec and state path.
"""
import argparse
import fcntl
import json
import os
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone


def timeout_data(info):
    """Event data for a run killed at its limit. `info` is run_supervision.timeout_info();
    step and finished are optional (a watcher without them omits them)."""
    data = {"reason": "timeout", "timeout": True}
    data.update({k: v for k, v in info.items() if v is not None})
    return data


def parse_ts(value):
    # datetime.fromisoformat rejects a trailing "Z" before Python 3.11, and GitHub
    # timestamps use it.
    if value.endswith(("Z", "z")):
        value = value[:-1] + "+00:00"
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.astimezone()


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class EventSpec:
    """What a watcher's events mean.

    event_types      every type the log accepts
    states           every queue state a request can be in (CLI filter choices)
    terminal         states a request never leaves
    transitions      event type -> state it moves a request into
    timestamp_fields event type -> entry field that records the event's ts
    request_event    the type that opens a request; initial_state is where it starts
    counters         event type -> entry field counting those events (counted even after
                     the request is terminal)
    reasons          event type -> entry field holding data["reason"] of that event
    """
    event_types: tuple
    states: tuple
    terminal: tuple
    transitions: dict
    timestamp_fields: dict
    request_event: str = "request_seen"
    initial_state: str = "queued"
    counters: dict = field(default_factory=dict)
    reasons: dict = field(default_factory=dict)


class EventLog:
    def __init__(self, path, spec, minutes_between):
        self.path = path
        self.spec = spec
        self.minutes_between = minutes_between

    def read(self):
        try:
            fh = open(self.path, encoding="utf-8")
        except FileNotFoundError:
            return []
        with fh:
            return [json.loads(line) for line in fh if line.strip()]

    def _requests(self, fh, request_marker, repo, pr):
        """Request events for repo#pr in file order, streamed from the start of `fh`.

        Lines that do not mention the request type are skipped without a JSON parse, so
        the cost of an append no longer includes parsing every event ever written.
        """
        fh.seek(0)
        for line in fh:
            if request_marker not in line:
                continue
            e = json.loads(line)
            if e["type"] == self.spec.request_event and e["repo"] == repo and e["pr"] == pr:
                yield e

    def append(self, etype, repo, pr, request_id=None, head_sha=None, ts=None, data=None):
        """Append one event. Returns (event, created).

        A request event with an existing request_id is not written (created=False).
        Only a request event, or an event without request_id, reads the log; an event
        carrying its request_id is appended without scanning. The log is never rotated:
        reduce() rebuilds queue state by replaying all of it, so dropping history would
        change what readers compute.
        Other types without request_id attach to the latest request for the PR;
        ValueError if the PR has none.
        """
        if etype not in self.spec.event_types:
            raise ValueError(f"unknown event type {etype!r}")
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            request_marker = json.dumps(self.spec.request_event)
            if etype == self.spec.request_event:
                request_id = request_id or uuid.uuid4().hex[:12]
                for e in self._requests(fh, request_marker, repo, pr):
                    if e["request_id"] == request_id:
                        return e, False
            elif not request_id:
                latest = None
                for latest in self._requests(fh, request_marker, repo, pr):
                    pass
                if latest is None:
                    raise ValueError(f"no request for {repo}#{pr}")
                request_id = latest["request_id"]
            event = {"ts": ts or now_iso(), "type": etype, "repo": repo, "pr": pr,
                     "request_id": request_id}
            if head_sha:
                event["head_sha"] = head_sha
            event["data"] = data or {}
            fh.seek(0, os.SEEK_END)
            fh.write(json.dumps(event, separators=(",", ":")) + "\n")
            fh.flush()
            return event, True

    def reduce(self, events, now=None):
        """Derive one queue entry per request_id. `now` is an aware datetime."""
        spec = self.spec
        now = now or datetime.now(timezone.utc)
        entries = {}
        for ev in events:
            rid = ev["request_id"]
            if ev["type"] == spec.request_event:
                if rid in entries:
                    continue
                entry = {
                    "request_id": rid, "repo": ev["repo"], "pr": ev["pr"],
                    "head_sha": ev.get("head_sha"), "state": spec.initial_state,
                    "requested_at": ev["ts"],
                }
                entry.update({f: 0 for f in spec.counters.values()})
                entry.update({f: None for f in spec.reasons.values()})
                entry["_end"] = None
                entry.update(ev.get("data") or {})
                entries[rid] = entry
                continue
            entry = entries.get(rid)
            if entry is None:
                continue
            if ev["type"] in spec.counters:
                entry[spec.counters[ev["type"]]] += 1
                continue
            if entry["state"] in spec.terminal:
                continue
            entry["state"] = spec.transitions[ev["type"]]
            entry[spec.timestamp_fields[ev["type"]]] = ev["ts"]
            if ev["type"] in spec.reasons:
                entry[spec.reasons[ev["type"]]] = (ev.get("data") or {}).get("reason")
            data = ev.get("data") or {}
            if data.get("timeout"):
                entry["timed_out"] = True
                for key in ("limit_minutes", "elapsed_minutes", "step", "finished"):
                    if key in data:
                        entry[f"timeout_{key}"] = data[key]
            if entry["state"] in spec.terminal:
                entry["_end"] = ev["ts"]
        out = []
        for entry in entries.values():
            end = parse_ts(entry.pop("_end")) if entry["_end"] else now
            entry.pop("_end", None)
            entry["wait_office_minutes"] = self.minutes_between(parse_ts(entry["requested_at"]), end)
            out.append(entry)
        return out


# --- CLI ---------------------------------------------------------------------


def format_table(entries):
    if not entries:
        return "(no requests)"
    return "\n".join(
        f"{e['repo']}#{e['pr']}  {e['request_id']}  {e['state']:<8}  wait {e['wait_office_minutes']}m"
        for e in entries
    )


def _build_parser(spec, description):
    p = argparse.ArgumentParser(description=description)
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("append", help="append one event")
    a.add_argument("type", choices=spec.event_types)
    a.add_argument("--repo", required=True)
    a.add_argument("--pr", required=True, type=int)
    a.add_argument("--request-id")
    a.add_argument("--head-sha")
    a.add_argument("--ts", help="ISO timestamp (default: now)")
    a.add_argument("--tool", help="stored as data.tool")
    a.add_argument("--reason", help="stored as data.reason")
    a.add_argument("--data", help="extra JSON object stored on the event")

    s = sub.add_parser("state", help="reduce the log to queue state")
    s.add_argument("--repo")
    s.add_argument("--pr", type=int)
    s.add_argument("--state", choices=spec.states)
    s.add_argument("--now", help="ISO timestamp to measure waits against")
    s.add_argument("--json", action="store_true")
    s.add_argument("--write", action="store_true", help="also write the snapshot to the state path")

    sub.add_parser("log-path", help="print the event log path")
    return p


def _cmd_append(args, parser, log, prog):
    data = {}
    if args.data:
        try:
            data = json.loads(args.data)
        except json.JSONDecodeError as exc:
            parser.error(f"--data is not valid JSON: {exc}")
        if not isinstance(data, dict):
            parser.error("--data must be a JSON object")
    if args.tool:
        data["tool"] = args.tool
    if args.reason:
        data["reason"] = args.reason
    try:
        event, created = log.append(args.type, args.repo, args.pr, args.request_id,
                                    args.head_sha, args.ts, data)
    except ValueError as exc:
        print(f"{prog}: {exc}", file=sys.stderr)
        return 1
    print(event["request_id"] if created else f"exists {event['request_id']}")
    return 0


def _cmd_state(args, log, state_path):
    now = parse_ts(args.now) if args.now else None
    entries = log.reduce(log.read(), now)
    entries = [e for e in entries
               if (not args.repo or e["repo"] == args.repo)
               and (args.pr is None or e["pr"] == args.pr)
               and (not args.state or e["state"] == args.state)]
    if args.write:
        os.makedirs(os.path.dirname(state_path), exist_ok=True)
        tmp = state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(entries, fh, indent=2)
        os.replace(tmp, state_path)
    print(json.dumps(entries, indent=2) if args.json else format_table(entries))
    return 0


def run_cli(argv, log, state_path, description, prog):
    """The shared command line over `log`; `state --write` snapshots to state_path."""
    parser = _build_parser(log.spec, description)
    args = parser.parse_args(argv)
    if args.cmd == "append":
        return _cmd_append(args, parser, log, prog)
    if args.cmd == "state":
        return _cmd_state(args, log, state_path)
    print(log.path)
    return 0
