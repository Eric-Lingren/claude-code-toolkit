import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pr-revise-watcher"))
import ledger  # noqa: E402


def test_steady_state_observe_does_not_rewrite(tmp_path, monkeypatch):
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(tmp_path))
    c = [{"id": "A", "body": "x"}]
    ledger.observe("o/r#1", c)
    ledger.mark_processed(["A"])
    ledger.observe("o/r#1", c)
    path = ledger.ledger_path()
    before = os.stat(path).st_mtime_ns
    res = ledger.observe("o/r#1", c)
    assert res["statuses"] == {"A": "known"}
    assert os.stat(path).st_mtime_ns == before


def test_edit_still_persisted(tmp_path, monkeypatch):
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(tmp_path))
    ledger.observe("o/r#1", [{"id": "A", "body": "x"}])
    ledger.mark_processed(["A"])
    res = ledger.observe("o/r#1", [{"id": "A", "body": "y"}])
    assert res["statuses"] == {"A": "edited"}
    assert ledger._load()["comments"]["A"]["fingerprint"] == ledger.fingerprint("y")
