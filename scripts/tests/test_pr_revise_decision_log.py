"""Tests for the pr-revise decision log writer and its correction-rate report."""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys

import pytest

SHARED = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SHARED / "scripts" / "pr-revise-watcher"))
import decision_log as dl  # noqa: E402

CR = SHARED / "scripts" / "usage" / "correction-rate.py"


def test_learning_entry_quote_is_short_excerpt_with_id():
    row = {"pr": "o/r#1", "comment_id": "c9", "comment": "x" * 600, "pile": "fix",
           "rule_id": "R1", "rules_version": 1, "decision": "reject"}
    quote = dl._learning_entry(row)["evidence"][0]["quote"]
    assert quote.startswith("comment c9: ")
    assert len(quote) <= len("comment c9: ") + dl.QUOTE_MAX

@pytest.mark.usefixtures("stamp_repo")
def test_override_learning_is_unsorted_and_accepted_by_real_writer(tmp_path, monkeypatch):
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    monkeypatch.delenv("PR_REVISE_LOG_LEARNING", raising=False)
    dl.append(row(), log_path=str(tmp_path / "decision-log.jsonl"))
    written = [json.loads(l) for l in (tmp_path / "unified-learnings.jsonl").read_text().splitlines()]
    assert [w["correction_kind"] for w in written] == ["unsorted"]


STUB = """#!/usr/bin/env python3
import os, sys
with open(os.environ["STUB_OUT"], "a") as fh:
    fh.write(sys.stdin.read().replace("\\n", " ") + "\\n")
"""


@pytest.fixture
def env(tmp_path):
    stub = tmp_path / "stub-log-learning.py"
    stub.write_text(STUB)
    out = tmp_path / "stub-out.txt"
    return {"log": str(tmp_path / "decision-log.jsonl"), "stub": str(stub), "out": out,
            "tmp": tmp_path}


def row(cid="C1", pile="fix", decision="drop", **kw):
    r = {"pr": "o/r#1", "round": 1, "comment_id": cid, "comment": "rename this",
         "pile": pile, "decision": decision, "rule_id": "r1", "rules_version": "1.0.0"}
    r.update(kw)
    return r


def append(env, r):
    old = os.environ.get("STUB_OUT")
    os.environ["STUB_OUT"] = str(env["out"])
    try:
        return dl.append(r, log_path=env["log"], learning_script=env["stub"])
    finally:
        if old is None:
            del os.environ["STUB_OUT"]
        else:
            os.environ["STUB_OUT"] = old


def learning_calls(env):
    return env["out"].read_text().splitlines() if env["out"].exists() else []


def test_schema_rejects_unknown_pile_and_decision(env):
    with pytest.raises(dl.DecisionLogError):
        append(env, row(pile="maybe"))
    with pytest.raises(dl.DecisionLogError):
        append(env, row(decision="shrug"))
    assert not os.path.exists(env["log"])


def test_override_flag_must_match_mapping(env):
    with pytest.raises(dl.DecisionLogError):
        append(env, row(pile="ask", decision="drop", override=True))


@pytest.mark.parametrize("pile,decision,expected", [
    ("fix", "drop", True), ("fix", "decline", True), ("fix", "keep", False),
    ("fix", "fix", False), ("ignore", "fix", True), ("ignore", "keep", True),
    ("ignore", "drop", False), ("ignore", "decline", False),
    ("ask", "drop", False), ("ask", "fix", False), ("ask", "keep", False),
])
def test_override_mapping(pile, decision, expected):
    assert dl.is_override(pile, decision) is expected


def test_override_writes_row_and_one_learning_call(env):
    r = append(env, row(pile="fix", decision="drop"))
    assert r["override"] is True
    rows = dl.read(env["log"], "o/r#1", 1)
    assert len(rows) == 1 and rows[0]["override"] is True
    calls = learning_calls(env)
    assert len(calls) == 1
    payload = json.loads(calls[0])
    assert payload["reported_by"] == "pr-revise"
    assert "r1" in payload["lesson"] or "r1" in payload["problem"]


def test_non_override_writes_row_and_no_learning(env):
    append(env, row(pile="fix", decision="fix"))
    append(env, row(cid="C2", pile="ask", decision="drop"))
    assert len(dl.read(env["log"], "o/r#1", 1)) == 2
    assert learning_calls(env) == []


def test_row_persisted_immediately_and_resume_reads_back(env):
    append(env, row(cid="C1", pile="ask", decision="keep"))
    # Immediately on disk, before anything else runs.
    lines = pathlib.Path(env["log"]).read_text().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["comment_id"] == "C1"
    append(env, row(cid="C2", pile="ask", decision="keep"))
    assert dl.decided_ids(env["log"], "o/r#1", 1) == {"C1", "C2"}
    assert dl.read(env["log"], "o/r#1", 2) == []
    assert dl.read(env["log"], "o/other#9", 1) == []


def test_duplicate_append_is_noop_no_second_learning(env):
    append(env, row(pile="fix", decision="drop"))
    append(env, row(pile="fix", decision="drop"))
    assert len(dl.read(env["log"], "o/r#1", 1)) == 1
    assert len(learning_calls(env)) == 1


def test_failed_learning_call_rolls_back_row_so_retry_writes_learning(env):
    bad = env["tmp"] / "bad.py"
    bad.write_text("import sys; sys.exit(1)\n")
    with pytest.raises(dl.LearningWriteError):
        dl.append(row(pile="fix", decision="drop"), log_path=env["log"],
                  learning_script=str(bad))
    assert dl.read(env["log"], "o/r#1", 1) == []
    append(env, row(pile="fix", decision="drop"))
    assert len(dl.read(env["log"], "o/r#1", 1)) == 1
    assert len(learning_calls(env)) == 1


def history(*ids):
    return [{"id": i, "author": "bob", "body": "x"} for i in ids]


def test_reraised_rejected_fix_marked_dropped_but_needed(env):
    append(env, row(cid="C1", pile="fix", decision="decline"))
    new = {"id": "C9", "body": "please do rename"}
    rec = dl.mark_dropped_but_needed("o/r", 1, new, history("C1", "C9"),
                                     log_path=env["log"])
    assert rec["of_comment_id"] == "C1" and rec["comment_id"] == "C9"
    # idempotent
    assert dl.mark_dropped_but_needed("o/r", 1, new, history("C1", "C9"),
                                      log_path=env["log"]) is not None
    assert len(dl.dropped_but_needed(env["log"])) == 1


def test_no_mark_when_prior_not_a_dropped_fix(env):
    append(env, row(cid="C1", pile="fix", decision="fix"))
    append(env, row(cid="C2", pile="ask", decision="drop"))
    new = {"id": "C9", "body": "again"}
    assert dl.mark_dropped_but_needed("o/r", 1, new, history("C1", "C2", "C9"),
                                      log_path=env["log"]) is None
    assert dl.mark_dropped_but_needed("o/r", 1, new, [], log_path=env["log"]) is None
    assert dl.dropped_but_needed(env["log"]) == []


def run_cr(env, *extra):
    p = subprocess.run(
        [sys.executable, str(CR), "--week", "2026-W45", "--report-dir", str(env["tmp"]),
         "--learnings", str(env["tmp"] / "none.jsonl"), "--decision-log", env["log"], *extra],
        capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def test_correction_rate_reports_dropped_but_needed(env):
    append(env, row(cid="C1", pile="fix", decision="drop"))
    dl.mark_dropped_but_needed("o/r", 1, {"id": "C9", "body": "b"}, history("C1", "C9"),
                               log_path=env["log"])
    out = run_cr(env)
    assert out["decision_log"]["dropped_but_needed"] == 1
    assert out["decision_log"]["overrides"] == 1
    assert out["decision_log"]["decisions"] == 1
    assert "skills" in out and "lane" in out


def test_correction_rate_missing_log_reports_zero(env):
    out = run_cr(env)
    assert out["decision_log"] == {"decisions": 0, "overrides": 0, "dropped_but_needed": 0}


def test_cli_append_and_read(env):
    script = SHARED / "scripts" / "pr-revise-watcher" / "decision_log.py"
    e = dict(os.environ, STUB_OUT=str(env["out"]))
    p = subprocess.run([sys.executable, str(script), "--log", env["log"],
                        "--learning-script", env["stub"], "append", "--row",
                        json.dumps(row(pile="ignore", decision="keep"))],
                       capture_output=True, text=True, env=e)
    assert p.returncode == 0, p.stderr
    p = subprocess.run([sys.executable, str(script), "--log", env["log"], "read",
                        "--pr", "o/r#1", "--round", "1"], capture_output=True, text=True)
    assert json.loads(p.stdout)[0]["override"] is True
    assert len(learning_calls(env)) == 1


def test_only_log_learning_writes_unified_learnings():
    src = (SHARED / "scripts" / "pr-revise-watcher" / "decision_log.py").read_text()
    assert "unified-learnings" not in src
    assert "log-learning.py" in src
