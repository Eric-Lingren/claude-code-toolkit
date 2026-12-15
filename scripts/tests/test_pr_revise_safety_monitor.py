"""Tests for the pr-revise safety monitor: automatic pauses, alert, benchmark capture."""
import json
import os
import pathlib
import re
import sys

import jsonschema
import pytest

SHARED = pathlib.Path(__file__).resolve().parents[2]
WATCHER = SHARED / "scripts" / "pr-revise-watcher"
sys.path.insert(0, str(WATCHER))

import config  # noqa: E402
import benchmark  # noqa: E402
import decision_log  # noqa: E402
import safety_monitor  # noqa: E402
import switch  # noqa: E402

REPO, OTHER = "o/r", "o/other"
LEARNING_STUB = "#!/usr/bin/env python3\nimport sys\nsys.stdin.read()\n"


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    for name, rel in (("STATE_DIR", ""), ("SWITCH_FILE", "switch.json"), ("SWITCH_LOG", "switch-log.jsonl"),
                      ("SWITCH_LOCK", "switch.lock"), ("DECISION_LOG", "decision-log.jsonl"),
                      ("BENCHMARK_FILE", "benchmark.jsonl"), ("RUNS_DIR", "runs"),
                      ("PACKET_INDEX", "packet-index.json")):
        monkeypatch.setattr(config, name, str(tmp_path / rel) if rel else str(tmp_path))
    stub = tmp_path / "stub.py"
    stub.write_text(LEARNING_STUB)
    monkeypatch.setenv("PR_REVISE_LOG_LEARNING", str(stub))
    return tmp_path


class Notes:
    def __init__(self):
        self.calls = []

    def __call__(self, kind, key, title, message):
        self.calls.append({"kind": kind, "key": key, "title": title, "message": message})
        return True


def decide(repo, n, cid, pile="fix", decision="keep", rule="r1", pr=1, ts=None):
    row = {"pr": f"{repo}#{pr}", "round": 1, "comment_id": cid, "comment": f"text {cid}", "pile": pile,
           "decision": decision, "rule_id": rule, "rules_version": "1.0.0"}
    if ts:
        row["timestamp"] = ts
    decision_log.append(row)


def fixes(repo, kept, dropped, rule="r1"):
    i = 0
    for _ in range(kept):
        i += 1
        decide(repo, i, f"k{i}", decision="keep")
    for _ in range(dropped):
        i += 1
        decide(repo, i, f"d{i}", decision="drop", rule=rule)


def packet(home, repo, pr, comment_id, rule="r1"):
    d = home / "runs" / f"run-{repo.replace('/', '_')}-{pr}"
    d.mkdir(parents=True)
    pk = d / "packet.json"
    pk.write_text(json.dumps({"pr": f"{repo}#{pr}", "round": 1, "records": [{
        "comment_id": comment_id, "author": "rev", "comment": f"text {comment_id}", "pile": "fix",
        "facts": {"code_confirms_comment": True}, "evidence": ["ev"], "rule_id": rule,
        "rules_version": "1.0.0", "draft_reply": "x"}]}))
    (d / "run.json").write_text(json.dumps({"repo": repo, "pr": pr, "status": "done", "packet_path": str(pk)}))


def dbn(repo, pr, new, old):
    decide(repo, 0, old, decision="drop", pr=pr)
    decision_log._write(config.DECISION_LOG, {"kind": "dropped_but_needed", "pr": f"{repo}#{pr}",
                                              "comment_id": new, "of_comment_id": old,
                                              "timestamp": "2026-11-04T10:00:00Z"})


def test_dropped_but_needed_pauses_ignore_pile_for_that_repo_only():
    dbn(REPO, 1, "c2", "c1")
    decide(OTHER, 0, "x1", decision="keep")
    notes = Notes()
    safety_monitor.run(notifier=notes)
    assert switch.get(REPO, "ignore_pile") == "paused"
    assert switch.get(REPO, "auto_fix") == "on"
    assert switch.get(OTHER, "ignore_pile") == "on"
    assert switch.get(OTHER, "auto_fix") == "on"


def test_below_limit_does_not_pause():
    decide(REPO, 0, "c1", decision="keep")
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO) == {"auto_fix": "on", "ignore_pile": "on"}


def test_keep_rate_needs_ten_reviewed_before_pausing_auto_fix():
    fixes(REPO, 0, 9)  # 0% kept but only 9 reviewed
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "on"
    decide(REPO, 0, "d99", decision="drop")  # 10th
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "paused"
    assert switch.get(REPO, "ignore_pile") == "on"


def test_keep_rate_at_or_above_floor_does_not_pause():
    fixes(REPO, 9, 1)  # exactly 90%
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "on"


def test_keep_rate_uses_only_last_30_fix_items():
    fixes(REPO, 0, 5)  # old drops fall out of the window
    for i in range(30):
        decide(REPO, i, f"n{i}", decision="fix")
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "on"


def test_keep_rate_ignores_non_fix_piles():
    for i in range(12):
        decide(REPO, i, f"a{i}", pile="ask", decision="drop")
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "on"


def test_monitor_can_only_write_paused(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("monitor must not resume")
    monkeypatch.setattr(switch, "resume", boom)
    dbn(REPO, 1, "c2", "c1")
    fixes(OTHER, 0, 10)
    safety_monitor.run(notifier=Notes())
    rows = [json.loads(line) for line in open(config.SWITCH_LOG)]
    assert rows and all(r["to"] == "paused" and r["actor"] == "safety" for r in rows)
    src = (WATCHER / "safety_monitor.py").read_text()
    assert "resume" not in src and ".ON" not in src and '"on"' not in src


def test_alert_names_comment_and_rule_id():
    decide(REPO, 0, "c1", decision="drop", rule="rule-77")
    decision_log._write(config.DECISION_LOG, {"kind": "dropped_but_needed", "pr": f"{REPO}#1",
                                              "comment_id": "c2", "of_comment_id": "c1",
                                              "timestamp": "2026-11-04T10:00:00Z"})
    notes = Notes()
    safety_monitor.run(notifier=notes)
    assert len(notes.calls) == 1
    msg = notes.calls[0]["title"] + " " + notes.calls[0]["message"]
    assert "c2" in msg and "rule-77" in msg and REPO in msg
    assert notes.calls[0]["kind"] == "safety"


def test_keep_rate_alert_names_comment_and_rule_id():
    fixes(REPO, 0, 10, rule="rule-9")
    notes = Notes()
    safety_monitor.run(notifier=notes)
    msg = notes.calls[0]["message"]
    assert "d10" in msg and "rule-9" in msg


def test_offending_case_lands_in_benchmark(home):
    packet(home, REPO, 1, "c1", rule="rule-77")
    decide(REPO, 0, "c1", decision="drop", rule="rule-77")
    decision_log._write(config.DECISION_LOG, {"kind": "dropped_but_needed", "pr": f"{REPO}#1",
                                              "comment_id": "c2", "of_comment_id": "c1",
                                              "timestamp": "2026-11-04T10:00:00Z"})
    safety_monitor.run(notifier=Notes())
    cases = benchmark.cases()
    assert len(cases) == 1
    c = cases[0]
    assert c["pinned"] is True and c["repo"] == REPO and c["rule_id"] == "rule-77"
    assert c["claude_pile"] == "fix" and c["user_decision"] == "drop" and c["rules_version"] == "1.0.0"
    assert c["facts"] == {"code_confirms_comment": True} and c["comment_id"] == "c1"


def test_keep_rate_pause_adds_dropped_cases_to_benchmark():
    fixes(REPO, 0, 10)
    safety_monitor.run(notifier=Notes())
    assert len(benchmark.cases()) == 10


def test_pause_is_logged_with_reason_and_not_repeated():
    fixes(REPO, 0, 10)
    notes = Notes()
    safety_monitor.run(notifier=notes)
    safety_monitor.run(notifier=notes)
    rows = [json.loads(line) for line in open(config.SWITCH_LOG)]
    assert len(rows) == 1 and "keep rate" in rows[0]["reason"]
    assert len(notes.calls) == 1
    assert len(benchmark.cases()) == 10  # no duplicates


def test_resume_clears_old_evidence():
    fixes(REPO, 0, 10)
    safety_monitor.run(notifier=Notes())
    switch.resume(REPO, "auto_fix", "fixed rules", "user said resume")
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "on"


def test_benchmark_add_case_dedupes_and_keeps_pinned():
    case = {"repo": REPO, "pr": f"{REPO}#1", "comment_id": "c1", "facts": {}, "claude_pile": "fix",
            "rule_id": "r", "rules_version": "1.0.0", "user_decision": "drop"}
    benchmark.add_case(case)
    benchmark.add_case(case)
    cs = benchmark.cases()
    assert len(cs) == 1 and cs[0]["pinned"] is True


def test_thresholds_come_from_one_config_file_with_schema(tmp_path, monkeypatch):
    t = safety_monitor.load_thresholds()
    schema = json.load(open(config.SAFETY_THRESHOLDS_SCHEMA))
    jsonschema.validate(t, schema)
    assert t == {"dropped_but_needed_limit": 1, "keep_rate_floor": 0.9, "window": 30, "min_reviewed": 10}
    custom = tmp_path / "t.json"
    custom.write_text(json.dumps({"dropped_but_needed_limit": 1, "keep_rate_floor": 0.5,
                                  "window": 30, "min_reviewed": 10}))
    monkeypatch.setattr(config, "SAFETY_THRESHOLDS", str(custom))
    fixes(REPO, 5, 5)  # 50% is not below 0.5
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "on"


def test_no_threshold_flag_or_env_path():
    parser = safety_monitor._parser()
    opts = [o for a in parser._actions for o in a.option_strings]
    assert not [o for o in opts if re.search(r"limit|floor|window|min|rate|thresh", o)]
    src = (WATCHER / "safety_monitor.py").read_text()
    assert "environ" not in src and "getenv" not in src


def test_watcher_tick_runs_the_monitor(monkeypatch):
    import watcher
    calls = []
    monkeypatch.setattr(watcher.safety_monitor, "run", lambda *a, **k: calls.append(1))
    monkeypatch.setattr(watcher, "load_state", lambda: {"prs": {}})
    monkeypatch.setattr(watcher, "supervise", lambda *a: None)
    monkeypatch.setattr(watcher, "in_hours", lambda at: False)
    monkeypatch.setattr(watcher, "save_state", lambda s: None)
    watcher.tick()
    assert calls == [1]


def test_session_write_decision_runs_the_monitor(monkeypatch):
    import review_session
    calls = []
    monkeypatch.setattr(review_session.safety_monitor, "run", lambda *a, **k: calls.append(1))
    s = review_session.Session.__new__(review_session.Session)
    s.pr_key, s._decisions = f"{REPO}#1", {1: {}}
    it = {"round": 1, "comment_id": "c1", "comment": "t", "pile": "fix", "rule_id": "r1",
          "rules_version": "1.0.0"}
    s.write_decision(it, "keep")
    assert calls == [1]


# --- offsets: the monitor remembers what it has seen (T-0435) ---------------------------------


def _state_file():
    return os.path.join(config.STATE_DIR, "safety-monitor-state.json")


def test_trip_still_fires_after_offsets_are_saved():
    fixes(REPO, 9, 0)
    safety_monitor.run(notifier=Notes())
    assert os.path.exists(_state_file())
    assert switch.get(REPO, "auto_fix") == "on"
    decide(REPO, 0, "d1", decision="drop")
    decide(REPO, 0, "d2", decision="drop")  # 9 kept of 11 = 82%
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "paused"


def test_dropped_but_needed_trips_after_offsets_are_saved():
    decide(OTHER, 0, "x1", decision="keep")
    safety_monitor.run(notifier=Notes())
    dbn(REPO, 1, "c2", "c1")
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "ignore_pile") == "paused"
    assert switch.get(OTHER, "ignore_pile") == "on"


def test_unchanged_logs_skip_reading_the_decision_log(monkeypatch):
    decide(REPO, 0, "c1", decision="keep")
    safety_monitor.run(notifier=Notes())

    def boom(*a, **k):
        raise AssertionError("decision log was read")
    monkeypatch.setattr(decision_log, "all_rows", boom)
    assert safety_monitor.run(notifier=Notes()) == []


def test_untouched_repo_is_not_evaluated(monkeypatch):
    decide(OTHER, 0, "x1", decision="keep")
    safety_monitor.run(notifier=Notes())
    decide(OTHER, 0, "x2", decision="keep")
    seen = []
    real = switch.pause
    monkeypatch.setattr(switch, "pause", lambda repo, *a, **k: seen.append(repo) or real(repo, *a, **k))
    safety_monitor.run(notifier=Notes())
    assert seen == []


def test_truncated_log_resets_offset_and_still_trips():
    for i in range(3):
        decide(OTHER, i, f"x{i}", decision="keep")
    safety_monitor.run(notifier=Notes())
    open(config.DECISION_LOG, "w").close()  # rotated: now smaller than the saved offset
    fixes(REPO, 0, 10)
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "paused"


def test_rewritten_log_of_same_size_is_reread():
    fixes(REPO, 10, 0)
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "on"
    text = pathlib.Path(config.DECISION_LOG).read_text()
    pathlib.Path(config.DECISION_LOG).write_text(text.replace('"decision":"keep"', '"decision":"drop"'))
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "paused"


def test_failed_evaluation_does_not_save_offsets(monkeypatch):
    fixes(REPO, 0, 10)

    def boom(*a, **k):
        raise switch.SwitchError("boom")
    with monkeypatch.context() as m:
        m.setattr(switch, "pause", boom)
        with pytest.raises(switch.SwitchError):
            safety_monitor.run(notifier=Notes())
    assert not os.path.exists(_state_file())
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "paused"


def test_changed_thresholds_force_full_evaluation(monkeypatch):
    fixes(REPO, 9, 1)  # 90%: at floor
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "on"
    real = safety_monitor.load_thresholds
    monkeypatch.setattr(safety_monitor, "load_thresholds", lambda: dict(real(), keep_rate_floor=0.95))
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "paused"


def test_resume_cuts_off_old_rows_after_offsets_saved():
    fixes(REPO, 0, 10)
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "paused"
    switch.resume(REPO, "auto_fix", "ok", "user said so")
    safety_monitor.run(notifier=Notes())
    assert switch.get(REPO, "auto_fix") == "on"
