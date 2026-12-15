#!/usr/bin/env python3
"""Per-repo switch file for the pr-revise watcher: read, pause, resume, list.

Contract: contracts/pr-revise-switch-contract.md (schema: pr-revise-switch-schema.json).
State file and change log live under config.STATE_DIR (env PR_REVISE_WATCHER_HOME).

  switch.py get    --repo R [--piece P]
  switch.py list
  switch.py pause  --repo R --piece P --reason TEXT [--by safety|user]
  switch.py resume --repo R --piece P --reason TEXT --user-command TEXT

Rules: a missing repo or piece resolves to the schema default ("on"). `pause` is the
only path the safety monitor uses and it can write "paused" only. `resume` writes "on"
only and needs the user's command. Every change appends a row (ts, reason, ...) to the
change log; a call that changes nothing logs nothing.

Exit codes: 0 ok, 1 invalid/unreadable state file or write failure, 2 bad arguments.
"""
import argparse
import fcntl
import json
import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import atomic_json  # noqa: E402
import config  # noqa: E402
import cli_kit  # noqa: E402  (watcher-core, on sys.path via config)

import jsonschema  # noqa: E402

PAUSED = "paused"
ON = "on"
ACTORS = ("safety", "user")


class SwitchError(Exception):
    """Bad arguments (exit 2)."""


class StateError(Exception):
    """Invalid or unreadable state file, or failed write (exit 1)."""


# --- schema-derived vocabulary ---------------------------------------------


def _schema():
    with open(config.SWITCH_SCHEMA) as f:
        return json.load(f)


def pieces():
    return tuple(_schema()["definitions"]["repo_entry"]["properties"])


def default_state():
    return _schema()["definitions"]["state"]["default"]


def _check_repo(repo):
    pattern = _schema()["propertyNames"]["pattern"]
    if not isinstance(repo, str) or not re.match(pattern, repo):
        raise SwitchError(f"bad repo {repo!r}: expected Org/Repo")


def _check_piece(piece):
    if piece not in pieces():
        raise SwitchError(f"unknown piece {piece!r}: expected one of {', '.join(pieces())}")


def _need_text(value, what):
    if not isinstance(value, str) or not value.strip():
        raise SwitchError(f"{what} is required and must be non-empty")
    return value.strip()


# --- state file ---------------------------------------------------------------


def _read_text():
    try:
        with open(config.SWITCH_FILE) as f:
            return f.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise StateError(f"cannot read {config.SWITCH_FILE}: {e}")


def _load():
    text = _read_text()
    if text is None:
        return {}, None
    try:
        data = json.loads(text)
    except ValueError as e:
        raise StateError(f"invalid state file {config.SWITCH_FILE}: {e}")
    try:
        jsonschema.validate(data, _schema())
    except jsonschema.ValidationError as e:
        raise StateError(f"invalid state file {config.SWITCH_FILE}: {e.message}")
    return data, text


def _write(data):
    jsonschema.validate(data, _schema())
    os.makedirs(config.STATE_DIR, exist_ok=True)
    atomic_json.write_json(config.SWITCH_FILE, data, prefix=".switch-", sort_keys=True,
                           trailing_newline=True, fsync=True)


def _restore(previous_text):
    if previous_text is None:
        try:
            os.remove(config.SWITCH_FILE)
        except OSError:
            pass
    else:
        tmp = config.SWITCH_FILE + ".tmp"
        with open(tmp, "w") as f:
            f.write(previous_text)
        os.replace(tmp, config.SWITCH_FILE)


def _append_log(row):
    os.makedirs(config.STATE_DIR, exist_ok=True)
    with open(config.SWITCH_LOG, "a") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")
        f.flush()
        os.fsync(f.fileno())


@contextmanager
def _locked():
    os.makedirs(config.STATE_DIR, exist_ok=True)
    with open(config.SWITCH_LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _resolve(entry):
    return {p: (entry or {}).get(p, default_state()) for p in pieces()}


# --- public API -----------------------------------------------------------------


def get(repo, piece=None):
    """Resolved state: one piece's value, or {piece: value} for all pieces."""
    _check_repo(repo)
    if piece is not None:
        _check_piece(piece)
    data, _ = _load()
    resolved = _resolve(data.get(repo))
    return resolved if piece is None else resolved[piece]


def list_all():
    data, _ = _load()
    return {repo: _resolve(entry) for repo, entry in sorted(data.items())}


def _change(repo, piece, new, row_extra):
    """Set repo/piece to `new` under the lock; log the change. Returns False if no change."""
    with _locked():
        data, previous_text = _load()
        old = _resolve(data.get(repo))[piece]
        if old == new:
            return False
        data.setdefault(repo, {})[piece] = new
        _write(data)
        row = {"ts": _now(), "repo": repo, "piece": piece, "from": old, "to": new, **row_extra}
        try:
            _append_log(row)
        except OSError as e:
            _restore(previous_text)
            raise StateError(f"cannot append to change log, change rolled back: {e}")
        return True


def pause(repo, piece, reason, by="safety"):
    """The safety-monitor path. Takes no value: it can only ever write "paused"."""
    _check_repo(repo)
    _check_piece(piece)
    reason = _need_text(reason, "--reason")
    if by not in ACTORS:
        raise SwitchError(f"--by must be one of {', '.join(ACTORS)}")
    return _change(repo, piece, PAUSED, {"actor": by, "reason": reason})


def resume(repo, piece, reason, user_command):
    """Turn a piece back on. Needs the user's explicit command; always logged as user."""
    _check_repo(repo)
    _check_piece(piece)
    reason = _need_text(reason, "--reason")
    command = _need_text(user_command, "--user-command")
    return _change(repo, piece, ON, {"actor": "user", "reason": reason, "command": command})


# --- CLI -------------------------------------------------------------------------


_Parser = cli_kit.make_parser_class("switch.py")


def _parser():
    ap = _Parser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=_Parser)
    g = sub.add_parser("get", help="resolved state for a repo (or one piece)")
    g.add_argument("--repo", required=True)
    g.add_argument("--piece")
    sub.add_parser("list", help="resolved state of every repo in the file")
    p = sub.add_parser("pause", help="pause a piece (writes 'paused' only)")
    p.add_argument("--repo", required=True)
    p.add_argument("--piece", required=True)
    p.add_argument("--reason", required=True)
    p.add_argument("--by", default="safety", help="safety (default) or user")
    r = sub.add_parser("resume", help="turn a piece back on (explicit user command)")
    r.add_argument("--repo", required=True)
    r.add_argument("--piece", required=True)
    r.add_argument("--reason", required=True)
    r.add_argument("--user-command", required=True)
    return ap


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        if args.cmd == "get":
            out = get(args.repo, args.piece)
            if args.piece:
                print(out)
            else:
                print(json.dumps({"repo": args.repo, "pieces": out}))
        elif args.cmd == "list":
            print(json.dumps(list_all(), indent=2))
        elif args.cmd == "pause":
            changed = pause(args.repo, args.piece, args.reason, args.by)
            print(f"{args.repo} {args.piece}: paused" if changed
                  else f"{args.repo} {args.piece}: already paused")
        elif args.cmd == "resume":
            changed = resume(args.repo, args.piece, args.reason, args.user_command)
            print(f"{args.repo} {args.piece}: on" if changed
                  else f"{args.repo} {args.piece}: already on")
    except SwitchError as e:
        print(f"switch.py: {e}", file=sys.stderr)
        return 2
    except StateError as e:
        print(f"switch.py: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
