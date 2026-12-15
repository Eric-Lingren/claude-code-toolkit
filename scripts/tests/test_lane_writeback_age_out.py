import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import lane_wb_support as support

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wb = _load("lane_writeback")
config = _load("config")

NOW = datetime(2026, 11, 17, 12, 0, 0, tzinfo=timezone.utc)
SHA = "abc123def456"


def iso(days_ago):
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def make(tmp_path, monkeypatch, **extra):
    """One applied row L1 (interactive apply, no merged_sha) with a stored quote."""
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    row = {"schema_version": "2", "id": "L1", "timestamp": "2026-10-01T00:00:00Z", "type": "self",
           "reported_by": "t", "improves": "skill-x", "improves_type": "skill",
           "cause": "general_best_practice", "cause_label": None, "problem": "p", "why_missed": "w",
           "lesson": "l", "fix": "f", "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
           "confidence": "confirmed", "status": "applied", "applied_quote": support.QUOTE, **extra}
    (tmp_path / "unified-learnings.jsonl").write_text(json.dumps(row) + "\n")
    support.arm(monkeypatch, wb)


def row(tmp_path):
    return {r["id"]: r for r in config.read_jsonl(tmp_path / "unified-learnings.jsonl")}["L1"]


def test_applied_8_days_ago_without_change_record_returns_to_captured(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, applied_at=iso(8))
    res = wb.writeback(lambda: [], tmp_path, now=NOW)
    assert not res["errors"], res
    assert res["returned"] == ["L1"]
    got = row(tmp_path)
    assert got["status"] == "captured"
    assert got["applied_quote"] == support.QUOTE and "applied_at" not in got


def test_applied_6_days_ago_without_change_record_stays_applied(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, applied_at=iso(6))
    res = wb.writeback(lambda: [], tmp_path, now=NOW)
    assert "returned" not in res
    got = row(tmp_path)
    assert got["status"] == "applied" and got["applied_quote"] == support.QUOTE


def test_applied_8_days_ago_with_change_record_is_verified_not_aged_out(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, applied_at=iso(8))
    res = wb.writeback(lambda: [support.change(ids=("L1",), sha=SHA)], tmp_path, now=NOW)
    assert res["applied"] == ["L1"] and "returned" not in res
    got = row(tmp_path)
    assert got["status"] == "applied" and got["merged_sha"] == SHA


def test_legacy_applied_row_without_applied_at_is_never_aged_out(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    res = wb.writeback(lambda: [], tmp_path, now=NOW)
    assert "returned" not in res
    assert row(tmp_path)["status"] == "applied"


def test_verified_row_with_merged_sha_is_not_aged_out(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, applied_at=iso(30), merged_sha=SHA)
    res = wb.writeback(lambda: [], tmp_path, now=NOW)
    assert "returned" not in res
    assert row(tmp_path)["status"] == "applied"


def test_age_out_is_idempotent(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, applied_at=iso(8))
    wb.writeback(lambda: [], tmp_path, now=NOW)
    again = wb.writeback(lambda: [], tmp_path, now=NOW)
    assert again == {"applied": [], "rejected": [], "errors": []}


def test_missing_records_folder_skips_age_out(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, applied_at=iso(8))
    res = wb.writeback(learnings_dir=tmp_path, records_dir=tmp_path / "no-such-folder", now=NOW)
    assert "returned" not in res and "reverted" not in res
    assert row(tmp_path)["status"] == "applied"


def test_late_merge_after_age_out_still_verifies(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, applied_at=iso(8))
    wb.writeback(lambda: [], tmp_path, now=NOW)
    assert row(tmp_path)["status"] == "captured"
    res = wb.writeback(lambda: [support.change(ids=("L1",), sha=SHA)], tmp_path, now=NOW)
    assert res["applied"] == ["L1"] and not res["errors"], res
    got = row(tmp_path)
    assert got["status"] == "applied" and got["merged_sha"] == SHA
