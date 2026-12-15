#!/usr/bin/env python3
"""Headless reply-drafting step for pr-revise-watcher.

One `claude -p --agent reply-drafter` call per comment. The voice profile is resolved at run time through
resources/voice-routing.json (never a hard-coded filename). Every draft is checked by reply_check.py;
a violating draft is retried once with the violations, then marked failed.

Input: JSON list on stdin or --input. Per comment: id, body, author, kind, pile (fix|ask|ignore), reason,
  optional fix_summary (fix), out_of_scope (offer follow-up ticket), disputed (draft pushback, held for user).
Output: JSON list of {id, pile, intent, hold, status: drafted|failed, reply_body, errors}.
Env: PR_REVISE_CLAUDE_BIN swaps the binary (REPLY_DRAFTS_CLAUDE_BIN is a fallback alias); the
  default is config.CLAUDE_BIN_DEFAULT, an absolute path. Tests use a stub.
CLI: reply_drafts.py [--input F] [--skill pr-revise]
"""
import argparse
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

_d = Path(__file__).resolve().parent
RES = _d.parent.parent / "resources"
AGENT = "reply-drafter"
DEFAULT_SKILL = "pr-revise"
TIMEOUT_S = int(os.environ.get("REPLY_DRAFTS_TIMEOUT_S", "300"))

sys.path.insert(0, str(_d))
import config  # noqa: E402

_spec = importlib.util.spec_from_file_location("reply_check", _d / "reply_check.py")
reply_check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reply_check)


def resolve_voice(skill=DEFAULT_SKILL, routing_path=None, profiles_dir=None):
    routing = json.loads(Path(routing_path or RES / "voice-routing.json").read_text())
    pdir = Path(profiles_dir or RES / "voice-profiles")
    names = routing["skills"][skill]
    if isinstance(names, str):
        names = [names]
    return "\n\n".join((pdir / routing["profiles"][n]["file"]).read_text() for n in names)


def intent_of(c):
    if c.get("disputed"):
        return "pushback"
    if c.get("out_of_scope"):
        return "followup_ticket"
    return {"fix": "acknowledge_fix", "ask": "answer"}.get(c.get("pile"), "respond")


def call_claude(claude_bin, request):
    cmd = [claude_bin, "-p", "Draft the reply for the JSON request on stdin. Output the JSON object only.",
           "--agent", AGENT, "--settings", config.write_worker_settings()]
    p = subprocess.run(cmd, input=json.dumps(request), text=True, capture_output=True, timeout=TIMEOUT_S,
                       env=config.claude_env())
    if p.returncode:
        raise RuntimeError(f"claude exited {p.returncode}: {(p.stderr or p.stdout).strip()[-300:]}")
    try:
        out = json.loads(p.stdout)
    except ValueError:
        s, e = p.stdout.find("{"), p.stdout.rfind("}")
        try:
            out = json.loads(p.stdout[s:e + 1]) if 0 <= s < e else None
        except ValueError:
            out = None
    if not isinstance(out, dict) or not isinstance(out.get("reply_body"), str):
        raise ValueError("output is not JSON with a string reply_body")
    return out["reply_body"].strip()


def draft_one(c, voice, claude_bin):
    intent = intent_of(c)
    req = {"voice_profile": voice, "intent": intent, "comment": {k: c.get(k) for k in
           ("id", "body", "author", "kind", "pile", "reason", "fix_summary")}}
    res = {"id": c.get("id"), "pile": c.get("pile"), "intent": intent, "hold": intent == "pushback",
           "status": "failed", "reply_body": None, "errors": []}
    for _ in range(2):
        try:
            body = call_claude(claude_bin, req)
        except Exception as e:  # noqa: BLE001
            res["errors"] = [str(e)]
            req["violations"] = [str(e)]
            continue
        viol = reply_check.check(body, c.get("author"), c.get("pile"), c.get("body"))
        if not viol:
            res.update(status="drafted", reply_body=body, errors=[])
            return res
        res["errors"] = [f"{x['rule']}: {x['detail']}" for x in viol]
        req["violations"] = viol
    return res


def run(comments, claude_bin=None, skill=DEFAULT_SKILL, routing_path=None, profiles_dir=None):
    claude_bin = claude_bin or config.claude_bin()
    voice = resolve_voice(skill, routing_path, profiles_dir)
    return [draft_one(c, voice, claude_bin) for c in comments]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--input")
    ap.add_argument("--skill", default=DEFAULT_SKILL)
    a = ap.parse_args()
    data = json.load(open(a.input) if a.input else sys.stdin)
    print(json.dumps(run(data, skill=a.skill), indent=2))
