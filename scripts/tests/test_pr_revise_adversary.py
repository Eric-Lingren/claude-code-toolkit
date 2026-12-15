"""Tests for evidence_pack.py and adversary_step.py (adversary refutes fact answers, persona-judge rules).

The claude binary is stubbed (PR_REVISE_CLAUDE_BIN); no model is called. The stub reads canned
responses keyed "<agent>:<comment id>" from script.json, one per call in order, and counts calls.
"""
import importlib
import json
import os
import stat
import sys

import pytest

SHARED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
HERE = os.path.join(SHARED, "scripts", "pr-revise-watcher")
sys.path.insert(0, HERE)
import adversary_step  # noqa: E402
import config  # noqa: E402
import evidence_pack  # noqa: E402
import switch  # noqa: E402

STUB = """#!/usr/bin/env python3
import json, os, sys
agent = sys.argv[sys.argv.index("--agent") + 1]
req = json.loads(sys.stdin.read().split("INPUT:\\n", 1)[1])
cid = req["evidence_pack"]["comment"]["id"]
key = agent + ":" + cid
d = os.environ["STUB_DIR"]
script = json.load(open(d + "/script.json"))
calls = json.load(open(d + "/calls.json")) if os.path.exists(d + "/calls.json") else {}
n = calls.get(key, 0)
calls[key] = n + 1
json.dump(calls, open(d + "/calls.json", "w"))
if key not in script:
    sys.stderr.write("unscripted " + key)
    sys.exit(3)
resp = script[key][min(n, len(script[key]) - 1)]
print(json.dumps({"type": "result", "result": resp if isinstance(resp, str) else json.dumps(resp)}))
"""

REPO = "Org/Repo"
SCOPE = {"title": "T", "body": "Adds retry to sync",
         "ticket": {"found": True, "source": "linear", "id": "X-1", "title": "t", "body": "Add retry", "url": "u"},
         "changed_files": [{"path": "src/a.py", "status": "modified", "old_path": None, "lines": [3, 4]},
                           {"path": "src/b.py", "status": "added", "old_path": None, "lines": [1]}]}
FIX_RECORD = {"security_sensitive": False, "ticket_present": True, "code_confirms_comment": True,
              "on_changed_line": True, "fits_scope": True, "pr_did_not_drop_or_defer": True,
              "small_no_design_choice": True, "user_instruction": False,
              "praise_chatter_or_info_note": False}
ANSWERS = {"code_confirms_comment": {"answer": True, "evidence": [{"quote": "def sync(): pass", "ref": "r"}]},
           "fits_scope": {"answer": True, "evidence": [{"quote": "Add retry", "ref": "ticket"}]}}


def item(cid, record=None, facts=None):
    return {"id": cid, "kind": "inline", "author": "alice", "author_type": "User",
            "body": "please add retry", "path": "src/a.py", "line": 3,
            "record": dict(record if record is not None else FIX_RECORD),
            "facts": facts if facts is not None else ANSWERS}


def refutation(fact="fits_scope"):
    return {"refutations": [{"fact": fact, "problem": "ticket does not mention retry here",
                             "quote": "Add retry", "ref": "ticket"}]}


def verdicts(cid, fact, verdict):
    return [{"ref_id": f"{cid}:{fact}", "verdict": verdict, "reason": "r"}]


@pytest.fixture
def stub(tmp_path, monkeypatch):
    p = tmp_path / "claude-stub"
    p.write_text(STUB)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PR_REVISE_CLAUDE_BIN", str(p))
    monkeypatch.setenv("STUB_DIR", str(tmp_path))
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(tmp_path / "state"))
    importlib.reload(config)
    importlib.reload(switch)
    importlib.reload(adversary_step)

    class S:
        def script(self, d):
            (tmp_path / "script.json").write_text(json.dumps(d))

        def calls(self):
            f = tmp_path / "calls.json"
            return json.loads(f.read_text()) if f.exists() else {}

        def log(self):
            f = tmp_path / "state" / "adversary-log.jsonl"
            return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []
    yield S()
    # Restore env first, then reload so later tests don't see a stale config.STATE_DIR.
    monkeypatch.undo()
    importlib.reload(config)
    importlib.reload(switch)
    importlib.reload(adversary_step)


# ---- evidence pack ----

def test_pack_has_comment_ticket_pr_description_and_changed_lines():
    pack = evidence_pack.build(item("c1"), SCOPE)
    assert pack["comment"]["id"] == "c1" and pack["comment"]["body"] == "please add retry"
    assert pack["ticket"]["body"] == "Add retry"
    assert pack["pr_description"] == "Adds retry to sync"
    assert pack["changed_lines"] == [{"path": "src/a.py", "lines": [3, 4]}]


def test_pack_without_ticket():
    pack = evidence_pack.build(item("c1"), {"title": "T", "body": "b",
                                            "ticket": {"found": False, "reason": "none"}, "changed_files": []})
    assert pack["ticket"] is None and pack["changed_lines"] == []


# ---- adversary step ----

def test_upheld_refutation_marks_fact_unknown_and_routes_to_ask(stub):
    stub.script({"pr-revise-adversary:c1": [refutation()],
                 "persona-judge:c1": [verdicts("c1", "fits_scope", "upheld")]})
    out = adversary_step.run_all([item("c1")], SCOPE, repo=REPO)[0]
    assert out["provisional"]["pile"] == "fix"
    assert out["record"]["fits_scope"] == "unknown"
    assert out["record"]["code_confirms_comment"] is True
    assert out["assignment"]["pile"] == "ask"


def test_rejected_refutation_leaves_fact_unchanged(stub):
    stub.script({"pr-revise-adversary:c1": [refutation()],
                 "persona-judge:c1": [verdicts("c1", "fits_scope", "rejected")]})
    out = adversary_step.run_all([item("c1")], SCOPE, repo=REPO)[0]
    assert out["record"]["fits_scope"] is True
    assert out["assignment"]["pile"] == "fix"


def test_ask_items_and_user_instructions_skip_adversary(stub):
    ask = dict(FIX_RECORD, code_confirms_comment="unknown")
    user = dict(FIX_RECORD, user_instruction=True)
    stub.script({})  # any call would exit 3 and be visible in calls
    outs = adversary_step.run_all([item("c1", ask), item("c2", user)], SCOPE, repo=REPO)
    assert stub.calls() == {}
    assert [o["skipped"] for o in outs] == ["provisional-ask", "user-instruction"]
    assert outs[1]["assignment"]["pile"] == "fix"


def test_step_runs_when_auto_fix_paused(stub):
    switch.pause(REPO, "auto_fix", "safety test")
    stub.script({"pr-revise-adversary:c1": [refutation()],
                 "persona-judge:c1": [verdicts("c1", "fits_scope", "rejected")]})
    out = adversary_step.run_all([item("c1")], SCOPE, repo=REPO)[0]
    assert stub.calls()["pr-revise-adversary:c1"] == 1
    assert out["provisional"]["pile"] == "fix"
    assert out["assignment"]["pile"] == "ask"  # paused switch still applied last
    assert out["assignment"]["rule_id"] == "switch-auto-fix-paused-ask"


def test_ignore_pile_item_goes_to_adversary(stub):
    rec = {"security_sensitive": False, "ticket_present": True, "praise_chatter_or_info_note": True}
    facts = {"fits_scope": ANSWERS["fits_scope"]}
    stub.script({"pr-revise-adversary:c1": [{"refutations": []}]})
    out = adversary_step.run_all([item("c1", rec, facts)], SCOPE, repo=REPO)[0]
    assert out["provisional"]["pile"] == "ignore"
    assert stub.calls().get("pr-revise-adversary:c1") == 1


def test_refutation_of_non_attackable_fact_is_dropped(stub):
    stub.script({"pr-revise-adversary:c1": [refutation("on_changed_line")]})
    out = adversary_step.run_all([item("c1")], SCOPE, repo=REPO)[0]
    assert out["verdicts"] == [] and out["record"]["on_changed_line"] is True
    assert "persona-judge:c1" not in stub.calls()


def test_every_refutation_and_verdict_is_logged(stub):
    stub.script({"pr-revise-adversary:c1": [refutation()],
                 "persona-judge:c1": [verdicts("c1", "fits_scope", "upheld")]})
    adversary_step.run_all([item("c1")], SCOPE, repo=REPO)
    log = stub.log()
    kinds = [r["event"] for r in log]
    assert "refutation" in kinds and "verdict" in kinds and "outcome" in kinds
    ref = next(r for r in log if r["event"] == "refutation")
    assert ref["ref_id"] == "c1:fits_scope" and ref["quote"] == "Add retry"
    ver = next(r for r in log if r["event"] == "verdict")
    assert ver["verdict"] == "upheld" and ver["ref_id"] == "c1:fits_scope"


def test_skips_are_logged(stub):
    stub.script({})
    adversary_step.run_all([item("c1", dict(FIX_RECORD, user_instruction=True))], SCOPE, repo=REPO)
    assert [r["event"] for r in stub.log()] == ["skipped"]


def test_adversary_failure_fails_safe_to_ask(stub):
    stub.script({})  # claude exits 3 on both attempts
    out = adversary_step.run_all([item("c1")], SCOPE, repo=REPO)[0]
    assert out["assignment"]["pile"] == "ask"
    assert out["record"]["fits_scope"] == "unknown" and out["record"]["code_confirms_comment"] == "unknown"


def test_judge_bad_output_retried(stub):
    stub.script({"pr-revise-adversary:c1": [refutation()],
                 "persona-judge:c1": [[{"error": "boom"}], verdicts("c1", "fits_scope", "rejected")]})
    out = adversary_step.run_all([item("c1")], SCOPE, repo=REPO)[0]
    assert stub.calls()["persona-judge:c1"] == 2
    assert out["assignment"]["pile"] == "fix"


# ---- persona-judge keeps seed mode, gains comment mode ----

def test_persona_judge_documents_both_modes():
    text = open(os.path.join(SHARED, "agents", "seed-review", "persona-judge.md")).read()
    for needle in ("evidence_pack_path", "transcript_path", "seed_path", "SPAN NOT FOUND IN TRANSCRIPT",
                   "comment_evidence_pack", "ref_id", "upheld", "rejected"):
        assert needle in text


def test_adversary_agent_registered():
    reg = json.load(open(os.path.join(SHARED, "agents", "registry.json")))
    entries = reg["agents"] if isinstance(reg, dict) else reg
    assert any(a["name"] == "pr-revise-adversary" and os.path.exists(os.path.join(SHARED, a["file"]))
               for a in entries)
    tiers = json.load(open(os.path.join(SHARED, "resources", "model-tiers.json")))
    assert "pr-revise-adversary" in tiers["agents"]
