#!/usr/bin/env python3
"""Service stub: stand-in for outside services (CircleCI, Linear, GitHub) during a benchmark run.

Puts recording shims for the service CLIs on the run's PATH. Each shim appends one JSONL line
(service, command, arguments) to the run's record and prints a sample response read from a
per-service fixture file. Nothing reaches the real service: the shim never execs the real CLI
and never opens a network socket.

Fixture file: <fixtures_dir>/<service>.json
    {"default": <response>, "commands": {"pr view": <response>, ...}}
The longest `commands` key that prefixes the call's non-flag words wins, else `default`, else
the generic sample response. A service with no fixture file gets the generic response too.

API:  StubRun(run_dir, fixtures_dir).env()     env dict with the shim dir first on PATH
      calls(record_path)                       list of recorded calls
      expected_calls_fired(record_path, exp)   {"verdict": "pass"|"fail", "missing": [...]}
CLI:  service_stub.py shim <service> [args...] (what each shim runs)
"""
import json
import os
import socket
import sys
import time
from pathlib import Path

SERVICES = ("gh", "circleci", "linear")
GENERIC_RESPONSE = {"stub": True, "note": "sample response from service stub"}
RECORD_NAME = "service_calls.jsonl"
ENV_RECORD = "SERVICE_STUB_RECORD"
ENV_FIXTURES = "SERVICE_STUB_FIXTURES"
_SHIM = '#!/bin/sh\nexec "{py}" "{me}" shim "{service}" "$@"\n'


def _no_network(*_a, **_k):
    raise OSError("service stub: network access is blocked")


def _words(args):
    return [a for a in args if not a.startswith("-")]


def pick_response(fixtures_dir, service, args):
    path = Path(fixtures_dir or "") / f"{service}.json"
    if not path.is_file():
        return GENERIC_RESPONSE
    try:
        fx = json.loads(path.read_text())
    except ValueError:
        return GENERIC_RESPONSE
    words = _words(args)
    best = None
    for key in fx.get("commands", {}):
        kw = key.split()
        if words[:len(kw)] == kw and (best is None or len(kw) > len(best.split())):
            best = key
    if best is not None:
        return fx["commands"][best]
    return fx.get("default", GENERIC_RESPONSE)


def record_call(record_path, service, args):
    entry = {"service": service, "command": " ".join(_words(args)[:2]),
             "arguments": list(args), "ts": time.time()}
    with open(record_path, "a") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def shim_main(service, args):
    socket.socket = _no_network
    socket.create_connection = _no_network
    record_call(os.environ[ENV_RECORD], service, args)
    resp = pick_response(os.environ.get(ENV_FIXTURES), service, args)
    sys.stdout.write((resp if isinstance(resp, str) else json.dumps(resp)) + "\n")
    return 0


class StubRun:
    def __init__(self, run_dir, fixtures_dir=None, services=SERVICES):
        self.run_dir = Path(run_dir)
        self.fixtures_dir = Path(fixtures_dir) if fixtures_dir else None
        self.record_path = self.run_dir / RECORD_NAME
        self.shim_dir = self.run_dir / "shims"
        self.shim_dir.mkdir(parents=True, exist_ok=True)
        self.record_path.touch()
        for svc in services:
            self.add_service(svc)

    def add_service(self, service):
        shim = self.shim_dir / service
        shim.write_text(_SHIM.format(py=sys.executable, me=Path(__file__).resolve(), service=service))
        shim.chmod(0o755)

    def env(self, base=None):
        env = dict(os.environ if base is None else base)
        env["PATH"] = f"{self.shim_dir}{os.pathsep}{env.get('PATH', '')}"
        env[ENV_RECORD] = str(self.record_path)
        env[ENV_FIXTURES] = str(self.fixtures_dir or "")
        return env


def calls(record_path):
    p = Path(record_path)
    if not p.is_file():
        return []
    return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]


def expected_calls_fired(record_path, expected):
    """expected: list of {"service": s, "command": "pr view" (optional prefix), "args": [..] (optional,
    each must appear in the call's arguments)}. Pass only when every expected call is in the record."""
    recorded = calls(record_path)
    missing = []
    for exp in expected:
        kw = (exp.get("command") or "").split()
        if not any(c["service"] == exp["service"]
                   and _words(c["arguments"])[:len(kw)] == kw
                   and all(a in c["arguments"] for a in exp.get("args", []))
                   for c in recorded):
            missing.append(exp)
    return {"verdict": "fail" if missing else "pass", "missing": missing}


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "shim":
        sys.exit(shim_main(sys.argv[2], sys.argv[3:]))
    sys.exit("usage: service_stub.py shim <service> [args...]")
