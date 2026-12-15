"""Tests for the forward benchmark: labeled cases from reviews, redacted replay snapshot, replay gate,
Claude rerun scoring with and without the judge step. No model is ever called: replay is asserted
call-free, the rerun uses a stub claude binary (PR_REVISE_CLAUDE_BIN)."""
import copy
import json
import os
import pathlib
import stat
import subprocess
import sys

import pytest

SHARED = pathlib.Path(__file__).resolve().parents[2]
WATCHER = SHARED / "scripts" / "pr-revise-watcher"
sys.path.insert(0, str(WATCHER))

import benchmark  # noqa: E402
import benchmark_rerun  # noqa: E402
import config  # noqa: E402
import decision_log  # noqa: E402
import replay  # noqa: E402
import review_session  # noqa: E402
import rules  # noqa: E402

REPO = "Secret-Org/secret-repo"
FIVE = {"security_sensitive": False, "ticket_present": True, "code_confirms_comment": True,
        "on_changed_line": True, "fits_scope": True, "pr_did_not_drop_or_defer": True,
        "small_no_design_choice": True}


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for name, rel in (("STATE_DIR", ""), ("SWITCH_FILE", "switch.json"), ("SWITCH_LOG", "switch-log.jsonl"),
                      ("SWITCH_LOCK", "switch.lock"), ("DECISION_LOG", "decision-log.jsonl"),
                      ("BENCHMARK_FILE", "benchmark.jsonl"), ("RUNS_DIR", "runs"),
                      ("ADVERSARY_LOG", "adversary-log.jsonl"), ("PACKET_INDEX", "packet-index.json")):
        monkeypatch.setattr(config, name, str(tmp_path / rel) if rel else str(tmp_path))
    stub = tmp_path / "learning-stub.py"
    stub.write_text("#!/usr/bin/env python3\nimport sys\nsys.stdin.read()\n")
    monkeypatch.setenv("PR_REVISE_LOG_LEARNING", str(stub))
    return tmp_path


def packet(tmp_path, cid="c1", comment="please add retry in secret/file.py", facts=None, pile="fix",
           watcher=False):
    """watcher=True: the layout a watcher run has, pipeline result under <rid>/out/ and only the
    supervision run.json (pid, no repo) at <rid>/."""
    run = tmp_path / "runs" / "r1"
    run.mkdir(parents=True, exist_ok=True)
    if watcher:
        (run / "run.json").write_text(json.dumps({"pid": 1, "started_epoch": 0}))
        run = run / "out"
        run.mkdir()
    pk = run / "packet.json"
    pk.write_text(json.dumps({"pr": f"{REPO}#7", "round": 1, "records": [
        {"comment_id": cid, "author": "alice-login", "comment": comment, "pile": pile,
         "facts": facts or dict(FIVE), "evidence": ["e"], "rule_id": "fix-all-five",
         "rules_version": "1.0.0", "draft_reply": ""}]}))
    (run / "run.json").write_text(json.dumps({"repo": REPO, "pr": 7, "packet_path": str(pk)}))


def row(cid="c1", pile="fix", decision="fix"):
    return {"pr": f"{REPO}#7", "round": 1, "comment_id": cid, "comment": "text", "pile": pile,
            "decision": decision, "rule_id": "fix-all-five", "rules_version": "1.0.0"}


def stored(cid, facts, pile, decision="keep", comment="body text", pinned=False):
    benchmark.add_case({"repo": REPO, "pr": f"{REPO}#7", "comment_id": cid, "comment": comment,
                        "facts": facts, "evidence": ["x"], "claude_pile": pile, "rule_id": "r",
                        "rules_version": "1.0.0", "user_decision": decision, "reason": "t"}, pinned=pinned)


# --- forward capture ------------------------------------------------------------------------------


def test_watcher_run_packet_record_is_found_under_out(home):
    packet(home, watcher=True)
    rec = benchmark.packet_record(REPO, 7, "c1")
    assert rec and rec["facts"] == FIVE
    assert benchmark.record_reviewed(row()) is True
    (c,) = benchmark.cases()
    assert c["facts"] == FIVE and c["evidence"] == ["e"]


def test_reviewed_packet_adds_labeled_case(home):
    packet(home)
    assert benchmark.record_reviewed(row()) is True
    (c,) = benchmark.cases()
    assert c["facts"] == FIVE and c["claude_pile"] == "fix" and c["user_decision"] == "fix"
    assert c["pinned"] is False and c["comment"].startswith("please add retry")
    assert benchmark.record_reviewed(row()) is False  # deduped
    assert len(benchmark.cases()) == 1


def test_review_session_write_decision_hooks_benchmark(home, monkeypatch):
    packet(home)
    seen = []
    monkeypatch.setattr(benchmark, "record_reviewed", lambda r: seen.append(r))
    monkeypatch.setattr(review_session.safety_monitor, "run", lambda: None)
    s = review_session.Session.__new__(review_session.Session)
    s.pr_key = f"{REPO}#7"
    s._decisions = {1: {}}
    it = {"round": 1, "comment_id": "c1", "comment": "t", "pile": "fix", "rule_id": "x", "rules_version": "1.0.0"}
    review_session.Session.write_decision(s, it, "fix")
    assert seen and seen[0]["comment_id"] == "c1" and seen[0]["decision"] == "fix"


def test_pause_comment_is_pinned_permanently_even_if_stored_unpinned(home):
    packet(home)
    benchmark.record_reviewed(row())
    assert benchmark.cases()[0]["pinned"] is False
    benchmark.add_case(benchmark.case_from_decision(row(), "paused"), pinned=True)
    (c,) = benchmark.cases()
    assert c["pinned"] is True and c["user_decision"] == "fix"
    benchmark.add_case(benchmark.case_from_decision(row(), "again"), pinned=False)
    assert benchmark.cases()[0]["pinned"] is True  # never lowered


def test_pinning_existing_case_failure_mid_write_keeps_store_intact(home, monkeypatch):
    packet(home)
    benchmark.record_reviewed(row())
    before = open(config.BENCHMARK_FILE).read()

    def boom(*a, **k):
        raise OSError("crash")
    monkeypatch.setattr(benchmark.os, "replace", boom)
    with pytest.raises(OSError):
        benchmark.add_case(benchmark.case_from_decision(row(), "paused"), pinned=True)
    assert open(config.BENCHMARK_FILE).read() == before
    d = os.path.dirname(config.BENCHMARK_FILE)
    assert not [f for f in os.listdir(d) if f.endswith(".tmp")]


def test_safety_monitor_pin_path_uses_pinned_add():
    src = (WATCHER / "safety_monitor.py").read_text()
    assert "add_case(benchmark.case_from_decision(row, p[\"reason\"]), pinned=True)" in src


# --- snapshot export ------------------------------------------------------------------------------


def test_export_replay_redacts_everything_but_facts(home):
    packet(home)
    benchmark.record_reviewed(row())
    out = home / "snap.json"
    assert benchmark.export_replay(str(out)) == 1
    text = out.read_text()
    for leak in ("Secret-Org", "secret-repo", "secret/file.py", "please add retry", "alice-login", "#7", "http"):
        assert leak not in text
    (c,) = json.loads(text)["cases"]
    assert set(c) == {"case_id", "facts", "expected_pile", "rule_id", "rules_version", "user_decision", "pinned"}
    assert len(c["case_id"]) == 16 and c["facts"] == rules.normalize_facts(FIVE) and c["expected_pile"] == "fix"


def test_committed_snapshot_is_facts_only_and_valid():
    snap = json.loads((SHARED / "contracts" / "pr-revise-replay-cases.json").read_text())
    for c in snap["cases"]:
        assert set(c) == {"case_id", "facts", "expected_pile", "rule_id", "rules_version", "user_decision", "pinned"}


# --- replay ---------------------------------------------------------------------------------------


def snapshot_case(cid="aaaa", facts=None, pile="fix"):
    return {"case_id": cid, "facts": dict(facts or FIVE), "expected_pile": pile, "rule_id": "fix-all-five",
            "rules_version": "1.0.0", "user_decision": "fix", "pinned": False}


def flipped_rules():
    doc = copy.deepcopy(rules.load_rules())
    for r in doc["rules"]:
        if r["id"] == "fix-all-five":
            r["pile"] = "ask"
    return doc


def test_replay_passes_on_unchanged_rules_and_empty_snapshot():
    assert replay.replay([snapshot_case()]) == []
    assert replay.replay([]) == []


def test_replay_fails_when_rules_flip_old_case_until_approved():
    doc = flipped_rules()
    (d,) = replay.replay([snapshot_case()], rules_doc=doc)
    assert d["stored"] == "fix" and d["new"] == "ask" and d["approved"] is False
    # an approval for another pile or another case does not count
    assert not replay.replay([snapshot_case()], [{"case_id": "aaaa", "pile": "ignore"}], doc)[0]["approved"]
    assert not replay.replay([snapshot_case()], [{"case_id": "zzzz", "pile": "ask"}], doc)[0]["approved"]
    assert replay.replay([snapshot_case()], [{"case_id": "aaaa", "pile": "ask"}], doc)[0]["approved"]


def test_replay_cli_exit_codes(home):
    cases, appr = home / "c.json", home / "a.json"
    cases.write_text(json.dumps({"cases": [snapshot_case(pile="ask")]}))  # stored ask, rules say fix
    appr.write_text(json.dumps({"approvals": []}))
    assert replay.main(["--cases", str(cases), "--approvals", str(appr)]) == 1
    appr.write_text(json.dumps({"approvals": [{"case_id": "aaaa", "pile": "fix"}]}))
    assert replay.main(["--cases", str(cases), "--approvals", str(appr)]) == 0


def test_committed_snapshot_replays_clean_with_committed_approvals():
    assert replay.main([]) == 0


def test_replay_uses_no_model_calls(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("replay must not spawn processes")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(os, "system", boom)
    monkeypatch.setenv("PR_REVISE_CLAUDE_BIN", "/nonexistent/claude")
    assert replay.replay([snapshot_case(), snapshot_case("b", {"ticket_present": False}, "ask")]) == []


# --- stats / ask rate -----------------------------------------------------------------------------


def test_ask_rate_reported_not_a_gate(home):
    stored("a", FIVE, "ask")
    stored("b", FIVE, "fix")
    s = benchmark.stats()
    assert s["ask_rate"] == 0.5 and s["total"] == 2 and s["gate"] is None
    # an all-ask store still replays clean: ask rate never feeds the replay verdict
    assert replay.replay([snapshot_case(pile="ask", facts={"ticket_present": False})]) == []


# --- rerun ----------------------------------------------------------------------------------------

STUB = """#!/usr/bin/env python3
import json, os, sys
agent = sys.argv[sys.argv.index("--agent") + 1]
req = json.loads(sys.stdin.read().split("INPUT:\\n", 1)[1])
if agent == "pr-revise-scope":
    q = req["comment"]["body"]
    out = {"answers": [{"fact": f, "answer": True, "evidence": [{"quote": q, "ref": "comment"}]}
                       for f in ("fits_scope", "pr_did_not_drop_or_defer", "small_no_design_choice")]}
elif agent == "pr-revise-adversary":
    q = req["evidence_pack"]["comment"]["body"]
    out = {"refutations": [{"fact": "fits_scope", "problem": "p", "quote": q, "ref": "comment"}]}
elif agent == "persona-judge":
    out = [{"ref_id": r["ref_id"], "verdict": "upheld", "reason": "r"} for r in req["refutations"]]
else:
    sys.exit(3)
print(json.dumps({"type": "result", "result": json.dumps(out)}))
"""


@pytest.fixture
def stub(tmp_path, monkeypatch):
    p = tmp_path / "claude-stub"
    p.write_text(STUB)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PR_REVISE_CLAUDE_BIN", str(p))


def test_rerun_scores_with_and_without_judge_and_reports_ask_rate(home, stub, capsys):
    stored("a", FIVE, "fix", decision="fix", comment="add retry")
    stored("b", FIVE, "fix", decision="fix", comment="rename var")
    assert benchmark_rerun.main([]) == 0
    rep = json.loads(capsys.readouterr().out)
    # without the judge the fresh facts keep the fix pile (user said fix); the judge upholds the
    # refutation, unknowns fits_scope and the comment lands in ask.
    assert rep["without_judge"] == {"pass": 2, "fail": 0, "score": 1.0}
    assert rep["with_judge"] == {"pass": 0, "fail": 2, "score": 0.0}
    assert rep["ask_rate"] == {"stored": 0.0, "without_judge": 0.0, "with_judge": 1.0}
    assert rep["gate"] is None


def test_rerun_appends_rows_and_since_resumes(home, stub, capsys, monkeypatch):
    stored("a", FIVE, "fix", decision="fix", comment="add retry")
    stored("b", FIVE, "fix", decision="fix", comment="rename var")
    cs = [c for c in benchmark.cases(None) if c.get("comment")]
    first = benchmark.case_id(cs[0])
    # interrupt after the first case: its row is already on disk
    real = benchmark_rerun.adversary_step.process
    calls = []

    def boom(*a, **k):
        if calls:
            raise KeyboardInterrupt
        calls.append(1)
        return real(*a, **k)
    monkeypatch.setattr(benchmark_rerun.adversary_step, "process", boom)
    with pytest.raises(KeyboardInterrupt):
        benchmark_rerun.main([])
    saved = benchmark_rerun.load_rows(benchmark_rerun._rows_path())
    assert [r["case_id"] for r in saved] == [first]
    monkeypatch.setattr(benchmark_rerun.adversary_step, "process", real)
    capsys.readouterr()
    assert benchmark_rerun.main(["--since", first]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["cases"] == 2


def test_rerun_if_changed_skips_second_run(home, stub, capsys):
    stored("a", FIVE, "fix", decision="fix", comment="add retry")
    benchmark_rerun.main(["--if-changed"])
    capsys.readouterr()
    assert benchmark_rerun.main(["--if-changed"]) == 0
    assert "skipped" in json.loads(capsys.readouterr().out)


def test_rerun_not_in_run_all_tests_and_replay_is_():
    # replay is collected as a pytest file under scripts/tests; the rerun is a manual script
    run_all = (SHARED.parent / "run-all-tests.sh").read_text()
    assert "claude-code-shared/scripts/tests" in run_all and "test_*.py" in run_all
    assert pathlib.Path(__file__).name.startswith("test_")
    assert "benchmark_rerun" not in run_all
