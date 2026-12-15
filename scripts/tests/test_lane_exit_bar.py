"""Exit bar: consecutive clean merged PRs (stored quote present at the merged sha), restarted at zero. All state is the per-test
LANE_STATE_DIR (conftest) and a tmp learnings dir; nothing touches the real lane state or benchmark files."""
import importlib.util
import json
from pathlib import Path

import lane_wb_support as support

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_xb", lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


xb = _load("exit_bar")
wb = _load("lane_writeback")
status = _load("lane_status")

SHA = "abc123def456"
LANE = "learnings-lane/skill-x"


def make(tmp_path, monkeypatch, ids=("L1",)):
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    rows = [{"schema_version": "2", "id": learning_id, "timestamp": "2026-10-01T00:00:00Z", "type": "self",
             "reported_by": "t", "improves": "skill-x", "improves_type": "skill",
             "cause": "general_best_practice", "cause_label": None, "problem": "p", "why_missed": "w",
             "lesson": "l", "fix": "f", "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
             "confidence": "confirmed", "status": "captured", "applied_quote": support.QUOTE} for learning_id in ids]
    (tmp_path / "unified-learnings.jsonl").write_text("".join(json.dumps(learning_row) + "\n" for learning_row in rows))


def pr(number, lid="L1", **kw):
    return support.change(ids=(lid,), sha=SHA, number=number, **kw)


def test_count_starts_at_zero_on_the_new_pipeline_marker():
    assert xb.count() == 0
    assert xb.target() == 10
    assert xb.render_line() == "exit bar: 0/10 clean PRs"


def test_old_ledger_marker_count_is_ignored(tmp_path, monkeypatch):
    assert xb.config.EXIT_BAR_PIPELINE != "requirement-ledger-v1"
    xb._path().parent.mkdir(parents=True, exist_ok=True)
    xb._path().write_text(json.dumps({"marker": "requirement-ledger-v1", "prs": [{"pr": 1, "clean": True}]}))
    assert xb.count() == 0


def test_marker_change_restarts_the_count(monkeypatch):
    xb.record(1, True)
    xb.record(2, True)
    assert xb.count() == 2
    monkeypatch.setattr(xb.config, "EXIT_BAR_PIPELINE", "ledger-v2")
    assert xb.count() == 0


def test_clean_pr_increments_and_is_not_double_counted(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    support.quotes_present(monkeypatch, wb)
    wb.writeback(lambda: [pr(7)], tmp_path)
    assert xb.count() == 1
    xb.record(7, True)
    assert xb.count() == 1


def test_failed_merged_sha_check_does_not_increment(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    support.quotes_present(monkeypatch, wb, missing=(support.FILE,))
    wb.writeback(lambda: [pr(7)], tmp_path)
    assert xb.count() == 0


def test_learning_with_no_stored_quote_does_not_increment(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    (tmp_path / "unified-learnings.jsonl").write_text(
        (tmp_path / "unified-learnings.jsonl").read_text().replace(', "applied_quote": "NEW LINE ADDED BY THE EDIT"', ""))
    support.quotes_present(monkeypatch, wb)
    wb.writeback(lambda: [pr(7)], tmp_path)
    assert xb.count() == 0


def test_unclean_pr_restarts_a_running_count(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1", "L2"))
    support.quotes_present(monkeypatch, wb)
    wb.writeback(lambda: [pr(1)], tmp_path)
    assert xb.count() == 1
    support.quotes_present(monkeypatch, wb, missing=(support.FILE,))
    wb.writeback(lambda: [pr(2, lid="L2")], tmp_path)
    assert xb.count() == 0


def test_a_changes_requested_label_no_longer_matters_to_the_bar(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    support.quotes_present(monkeypatch, wb)
    wb.writeback(lambda: [pr(7, labels=["learnings-lane", "changes-requested"])], tmp_path)
    assert xb.count() == 1


def test_lane_status_shows_the_count(capsys):
    xb.record(1, True)
    xb.record(2, True)
    status.main()
    assert "exit bar: 2/10 clean PRs" in capsys.readouterr().out
