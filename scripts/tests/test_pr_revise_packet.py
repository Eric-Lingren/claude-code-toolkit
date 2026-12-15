"""Tests for the pr-revise packet contract and validator."""
import json
import os
import pathlib
import subprocess
import sys

SHARED = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = SHARED / "scripts" / "pr-revise-watcher" / "packet.py"
sys.path.insert(0, str(SHARED / "scripts" / "pr-revise-watcher"))
import packet as pk  # noqa: E402
import ledger  # noqa: E402

FIVE_TRUE = {k: True for k in pk.FIVE}


def rec(cid, pile="ask", **facts):
    return {"comment_id": cid, "author": "bob", "comment": "c", "pile": pile,
            "facts": facts, "evidence": ["src/a.py:3 shows it"], "rule_id": "r",
            "rules_version": "1.0.0", "draft_reply": "ok"}


def packet(*records):
    return {"pr": "o/r#1", "round": 1, "records": list(records)}


COLLECT = {"items": [{"id": "A"}, {"id": "B"}]}


def test_valid_packet_passes():
    p = packet(rec("A", "fix", **FIVE_TRUE), rec("B"))
    assert pk.validate(p, COLLECT) == []


def test_missing_comment_fails():
    errs = pk.validate(packet(rec("A")), COLLECT)
    assert any("B has no record" in e for e in errs)


def test_duplicate_comment_fails():
    errs = pk.validate(packet(rec("A"), rec("A"), rec("B")), COLLECT)
    assert any("A appears 2 times" in e for e in errs)


def test_no_evidence_fails():
    r = rec("B")
    r["evidence"] = []
    assert pk.validate(packet(rec("A"), r), COLLECT)
    r["evidence"] = [" "]
    assert any("no evidence" in e for e in pk.validate(packet(rec("A"), r), COLLECT))


def test_fix_failed_condition_fails_unless_user_instruction():
    bad = dict(FIVE_TRUE, fits_scope=False)
    errs = pk.validate(packet(rec("A", "fix", **bad), rec("B")), COLLECT)
    assert any("fits_scope" in e for e in errs)
    ok = dict(bad, user_instruction=True)
    assert pk.validate(packet(rec("A", "fix", **ok), rec("B")), COLLECT) == []
    sec = dict(ok, security_sensitive=True)
    assert pk.validate(packet(rec("A", "fix", **sec), rec("B")), COLLECT)
    unk = dict(FIVE_TRUE, on_changed_line="unknown")
    assert pk.validate(packet(rec("A", "fix", **unk), rec("B")), COLLECT)


def test_failure_alerts_and_marks_nothing():
    alerts, marked = [], []
    errs = pk.process(packet(rec("A")), COLLECT, alerts=lambda t, m: alerts.append((t, m)),
                      mark=marked.extend)
    assert errs and len(alerts) == 1 and marked == []


def test_success_marks_processed_no_alert():
    alerts, marked = [], []
    errs = pk.process(packet(rec("A"), rec("B")), COLLECT,
                      alerts=lambda t, m: alerts.append(1), mark=marked.extend)
    assert errs == [] and alerts == [] and marked == ["A", "B"]


def test_schema_file_exists_in_contracts():
    assert (SHARED / "contracts" / "pr-revise-packet-schema.json").is_file()


def test_cli_fail_leaves_ledger_untouched(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(home))
    ledger.observe("o/r#1", [{"id": "A", "body": "x"}, {"id": "B", "body": "y"}])
    pf, cf = tmp_path / "p.json", tmp_path / "c.json"
    cf.write_text(json.dumps(COLLECT))
    env = {**os.environ, "PR_REVISE_WATCHER_HOME": str(home),
           "PR_REVISE_WATCHER_NOTIFY": "/usr/bin/true", "PR_REVISE_WATCHER_ALERTER": "",
           "PR_REVISE_WATCHER_CMUX": "/usr/bin/false"}
    cmd = [sys.executable, str(SCRIPT), "validate", str(pf), "--collect", str(cf)]
    pf.write_text(json.dumps(packet(rec("A"))))
    r = subprocess.run(cmd, env=env, capture_output=True, text=True)
    assert r.returncode == 1
    assert ledger._load()["comments"]["A"]["processed_fingerprint"] is None
    pf.write_text(json.dumps(packet(rec("A"), rec("B"))))
    r = subprocess.run(cmd, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert ledger._load()["comments"]["A"]["processed_fingerprint"] is not None


def test_default_alerts_uses_shared_spec_with_existing_notify_script(monkeypatch):
    import alert_kit
    import alerts
    import inspect
    assert "AlertSpec(" not in inspect.getsource(pk.default_alerts)
    monkeypatch.delenv("PR_REVISE_WATCHER_NOTIFY", raising=False)
    assert os.path.exists(alert_kit.notify_bin(alerts.SPEC))
    seen = {}
    monkeypatch.setattr(alert_kit, "banner", lambda spec, t, m, ws: seen.update(spec=spec))
    monkeypatch.setattr(alert_kit, "find_workspace", lambda spec: None)
    pk.default_alerts("t", "m")
    assert seen["spec"] is alerts.SPEC


def test_demoted_fix_flags_are_valid_in_packet():
    r = rec("B")
    r.update(demoted_fix=True, draft_stale=True, draft_reply="")
    assert pk.validate(packet(rec("A", "fix", **FIVE_TRUE), r), COLLECT) == []


def test_demoted_fix_flags_must_be_booleans():
    r = rec("B")
    r["draft_stale"] = "yes"
    assert any("draft_stale" in e for e in pk.validate(packet(rec("A", "fix", **FIVE_TRUE), r), COLLECT))
