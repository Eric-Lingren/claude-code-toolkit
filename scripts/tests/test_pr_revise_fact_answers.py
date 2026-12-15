"""Tests for fact_answers.py: fact-check and scope agent steps with quoted evidence.

The claude binary is stubbed (PR_REVISE_CLAUDE_BIN); no model is ever called. The stub reads a
script file of canned responses keyed "<agent>:<comment id>", one per call in order, and counts calls.
"""
import json
import os
import stat
import subprocess
import sys

import pytest

SHARED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
HERE = os.path.join(SHARED, "scripts", "pr-revise-watcher")
sys.path.insert(0, HERE)
import fact_answers  # noqa: E402

STUB = """#!/usr/bin/env python3
import json, os, sys
agent = sys.argv[sys.argv.index("--agent") + 1]
req = json.loads(sys.stdin.read().split("INPUT:\\n", 1)[1])
cid = (req.get("comment") or {}).get("id", "batch")
key = agent + ":" + cid
d = os.environ["STUB_DIR"]
script = json.load(open(d + "/script.json"))
calls = json.load(open(d + "/calls.json")) if os.path.exists(d + "/calls.json") else {}
n = calls.get(key, 0)
calls[key] = n + 1
json.dump(calls, open(d + "/calls.json", "w"))
resp = script[key][min(n, len(script[key]) - 1)]
if isinstance(resp, dict) and "exit" in resp:
    sys.stderr.write("boom")
    sys.exit(resp["exit"])
print(json.dumps({"type": "result", "result": resp if isinstance(resp, str) else json.dumps(resp)}))
"""

TICKET_TEXT = "Add retry to the sync job"
PR_BODY = "Follow-up: pagination is deferred to a later PR"


@pytest.fixture
def stub(tmp_path, monkeypatch):
    p = tmp_path / "claude-stub"
    p.write_text(STUB)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PR_REVISE_CLAUDE_BIN", str(p))
    monkeypatch.setenv("STUB_DIR", str(tmp_path))

    class S:
        def script(self, d):
            (tmp_path / "script.json").write_text(json.dumps(d))

        def calls(self):
            f = tmp_path / "calls.json"
            return json.loads(f.read_text()) if f.exists() else {}
    return S()


def item(cid, body="please add retry"):
    return {"id": cid, "kind": "inline", "author": "alice", "author_type": "User", "body": body,
            "path": "src/a.py", "line": 3}


SCOPE = {"title": "T", "body": PR_BODY,
         "ticket": {"found": True, "source": "linear", "id": "X-1", "title": "t", "body": TICKET_TEXT, "url": "u"},
         "changed_files": [{"path": "src/a.py", "status": "modified", "old_path": None, "lines": [3]}]}


def code_ok(quote="def sync(): pass"):
    return {"schema_version": "1", "verdict": "VERIFIED_TRUE", "summary": "s",
            "evidence": [{"source": "code", "ref": "https://github.com/o/r/blob/b/src/a.py#L3", "quote": quote}]}


def scope_ok(fits="true"):
    return {"answers": [
        {"fact": "fits_scope", "answer": True, "evidence": [{"quote": TICKET_TEXT, "ref": "ticket"}]},
        {"fact": "pr_did_not_drop_or_defer", "answer": False,
         "evidence": [{"quote": "pagination is deferred", "ref": "pr-description"}]},
        {"fact": "small_no_design_choice", "answer": "unknown", "evidence": []}]}


# ---- contract validation ----

def test_answer_without_quoted_evidence_fails_contract():
    errs = fact_answers.validate_answer({"fact": "fits_scope", "answer": True, "evidence": []})
    assert errs
    errs = fact_answers.validate_answer({"fact": "fits_scope", "answer": False,
                                         "evidence": [{"quote": "", "ref": "ticket"}]})
    assert errs


def test_unknown_may_have_no_evidence_and_valid_true_passes():
    assert not fact_answers.validate_answer({"fact": "fits_scope", "answer": "unknown", "evidence": []})
    assert not fact_answers.validate_answer(
        {"fact": "fits_scope", "answer": True, "evidence": [{"quote": "q", "ref": "ticket"}]})


def test_pile_of_evidence_rejected():
    ev = [{"quote": f"q{i}", "ref": "ticket"} for i in range(4)]
    assert fact_answers.validate_answer({"fact": "fits_scope", "answer": True, "evidence": ev})


def test_evidence_quote_must_come_from_supplied_text(stub):
    bad = scope_ok()
    bad["answers"][0]["evidence"][0]["quote"] = "invented sentence"
    stub.script({"pr-revise-scope:c1": [bad, bad]})
    out = fact_answers.answer_item(item("c1"), SCOPE, code_check=False)
    assert out["facts"]["fits_scope"]["answer"] == "unknown"
    assert "couldn't verify" in out["facts"]["fits_scope"]["reason"]


# ---- step behavior ----

def test_happy_path_both_agents(stub):
    stub.script({"investigator-code:c1": [code_ok()], "pr-revise-scope:c1": [scope_ok()]})
    out = fact_answers.answer_item(item("c1"), SCOPE)
    f = out["facts"]
    assert f["code_confirms_comment"]["answer"] is True
    assert f["code_confirms_comment"]["evidence"][0]["quote"] == "def sync(): pass"
    assert f["fits_scope"]["answer"] is True
    assert f["pr_did_not_drop_or_defer"]["answer"] is False
    assert f["small_no_design_choice"]["answer"] == "unknown"
    assert set(f) == {"code_confirms_comment", "fits_scope", "pr_did_not_drop_or_defer", "small_no_design_choice"}


def test_step_retries_once_on_failure(stub):
    stub.script({"investigator-code:c1": [{"exit": 1}, code_ok()], "pr-revise-scope:c1": [scope_ok()]})
    out = fact_answers.answer_item(item("c1"), SCOPE)
    assert out["facts"]["code_confirms_comment"]["answer"] is True
    assert stub.calls()["investigator-code:c1"] == 2


def test_step_does_not_retry_more_than_once(stub):
    stub.script({"investigator-code:c1": [{"exit": 1}], "pr-revise-scope:c1": [scope_ok()]})
    out = fact_answers.answer_item(item("c1"), SCOPE)
    assert stub.calls()["investigator-code:c1"] == 2
    assert out["facts"]["code_confirms_comment"]["answer"] == "unknown"


def test_contract_violation_is_retried_then_unknown(stub):
    no_evidence = {"schema_version": "1", "verdict": "VERIFIED_TRUE", "evidence": []}
    stub.script({"investigator-code:c1": [no_evidence], "pr-revise-scope:c1": [scope_ok()]})
    out = fact_answers.answer_item(item("c1"), SCOPE)
    assert stub.calls()["investigator-code:c1"] == 2
    assert out["facts"]["code_confirms_comment"]["answer"] == "unknown"


def test_single_comment_failure_marks_only_that_comment_unverified(stub):
    stub.script({
        "investigator-code:c1": [code_ok()], "pr-revise-scope:c1": [scope_ok()],
        "investigator-code:c2": [{"exit": 2}], "pr-revise-scope:c2": [{"exit": 2}],
        "investigator-code:c3": [code_ok()], "pr-revise-scope:c3": [scope_ok()]})
    res = fact_answers.answer_all([item("c1"), item("c2"), item("c3")], SCOPE)
    by = {r["id"]: r["facts"] for r in res}
    for good in ("c1", "c3"):
        assert by[good]["code_confirms_comment"]["answer"] is True
        assert by[good]["fits_scope"]["answer"] is True
    for name, a in by["c2"].items():
        assert a["answer"] == "unknown", name
        assert "couldn't verify" in a["reason"]


def test_verdict_mapping_false_and_insufficient(stub):
    false_ = code_ok()
    false_["verdict"] = "VERIFIED_FALSE"
    insufficient = {"schema_version": "1", "verdict": "INSUFFICIENT_EVIDENCE", "evidence": []}
    stub.script({"investigator-code:c1": [false_], "pr-revise-scope:c1": [scope_ok()],
                 "investigator-code:c2": [insufficient], "pr-revise-scope:c2": [scope_ok()]})
    assert fact_answers.answer_item(item("c1"), SCOPE)["facts"]["code_confirms_comment"]["answer"] is False
    assert fact_answers.answer_item(item("c2"), SCOPE)["facts"]["code_confirms_comment"]["answer"] == "unknown"


def test_fenced_output_is_parsed(stub):
    stub.script({"investigator-code:c1": ["```json\n" + json.dumps(code_ok()) + "\n```"],
                 "pr-revise-scope:c1": [scope_ok()]})
    assert fact_answers.answer_item(item("c1"), SCOPE)["facts"]["code_confirms_comment"]["answer"] is True


def test_cli(stub, tmp_path):
    stub.script({"investigator-code:c1": [code_ok()], "pr-revise-scope:c1": [scope_ok()]})
    c = tmp_path / "c.json"
    s = tmp_path / "s.json"
    c.write_text(json.dumps({"pr": "o/r#1", "items": [item("c1")]}))
    s.write_text(json.dumps(SCOPE))
    p = subprocess.run([sys.executable, os.path.join(HERE, "fact_answers.py"), "--collect", str(c),
                        "--scope", str(s)], capture_output=True, text=True, env=os.environ)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["answers"][0]["id"] == "c1"


# ---- registration ----

def test_scope_agent_registered_with_tier():
    reg = json.load(open(os.path.join(SHARED, "agents", "registry.json")))
    entry = next(a for a in reg["agents"] if a["name"] == "pr-revise-scope")
    assert entry["model"] in ("haiku", "sonnet")
    assert os.path.exists(os.path.join(SHARED, entry["file"]))
    tiers = json.load(open(os.path.join(SHARED, "resources", "model-tiers.json")))
    assert "pr-revise-scope" in tiers["agents"]
    assert tiers["tiers"][tiers["agents"]["pr-revise-scope"]]["model"] == entry["model"]
    head = open(os.path.join(SHARED, entry["file"])).read().split("---")[1]
    assert "name: pr-revise-scope" in head and f"model: {entry['model']}" in head


# ---- batched scope call ----

def batch_ok(*ids):
    return {"results": [{"id": i, "answers": scope_ok()["answers"]} for i in ids]}


def test_scope_batch_one_call_for_all_comments(stub):
    stub.script({"pr-revise-scope:batch": [batch_ok("c1", "c2")],
                 "investigator-code:c1": [code_ok()], "investigator-code:c2": [code_ok()]})
    out = fact_answers.answer_all([item("c1"), item("c2")], SCOPE)
    assert stub.calls()["pr-revise-scope:batch"] == 1
    assert "pr-revise-scope:c1" not in stub.calls() and "pr-revise-scope:c2" not in stub.calls()
    assert all(o["facts"]["fits_scope"]["answer"] is True for o in out)


def test_scope_batch_malformed_reply_falls_back_per_comment(stub):
    stub.script({"pr-revise-scope:batch": ["not json"],
                 "pr-revise-scope:c1": [scope_ok()], "pr-revise-scope:c2": [scope_ok()],
                 "investigator-code:c1": [code_ok()], "investigator-code:c2": [code_ok()]})
    out = fact_answers.answer_all([item("c1"), item("c2")], SCOPE)
    assert stub.calls()["pr-revise-scope:c1"] == 1 and stub.calls()["pr-revise-scope:c2"] == 1
    assert all(o["facts"]["fits_scope"]["answer"] is True for o in out)


def test_scope_batch_bad_entry_falls_back_only_for_that_comment(stub):
    bad = batch_ok("c1", "c2")
    bad["results"][1]["answers"][0]["evidence"][0]["quote"] = "invented text"
    stub.script({"pr-revise-scope:batch": [bad], "pr-revise-scope:c2": [scope_ok()],
                 "investigator-code:c1": [code_ok()], "investigator-code:c2": [code_ok()]})
    out = fact_answers.answer_all([item("c1"), item("c2")], SCOPE)
    assert "pr-revise-scope:c1" not in stub.calls() and stub.calls()["pr-revise-scope:c2"] == 1
    assert [o["facts"]["fits_scope"]["answer"] for o in out] == [True, True]


def test_scope_batch_skips_unknown_and_duplicate_ids(stub):
    stub.script({"pr-revise-scope:batch": [batch_ok("zz", "c1", "c1")]})
    got = fact_answers.scope_batch([item("c1"), item("c2")], SCOPE)
    assert set(got) == {"c1"}
