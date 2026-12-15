"""PR-level lane metrics: pr_url stored by the write-back from the change record, process-close flag cleared, cost and time digest."""
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

import lane_wb_support as support

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name, path=None):
    spec = importlib.util.spec_from_file_location(f"{name}_prm", path or lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wb = _load("lane_writeback")
config = _load("config")
lane_cost = _load("lane_cost")
rate = _load("correction_rate", lane_dir.parent / "usage" / "correction-rate.py")

UNIFIED = "unified-learnings.jsonl"
URL = "https://github.com/o/r/pull/7"


def make(tmp_path, monkeypatch, ids=("L1", "L2"), **extra):
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    rows = [{"schema_version": "2", "id": learning_id, "timestamp": "2026-10-01T00:00:00Z", "type": "self",
             "reported_by": "t", "improves": "skill-x", "improves_type": "skill",
             "cause": "general_best_practice", "cause_label": None, "problem": "p",
             "why_missed": "w", "lesson": "l", "fix": "f",
             "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
             "confidence": "confirmed", "status": "captured", "applied_quote": support.QUOTE, **extra} for learning_id in ids]
    (tmp_path / UNIFIED).write_text("".join(json.dumps(rows_by_id) + "\n" for rows_by_id in rows))
    support.arm(monkeypatch, wb)


def rows(tmp_path):
    return {rows_by_id["id"]: rows_by_id for rows_by_id in config.read_jsonl(tmp_path / UNIFIED)}


def pr(**kw):
    return support.change(sha="abc1234", **{"url": URL, **kw})


# --- write-back stores pr_url --------------------------------------------------------------------------------

def test_recorded_pr_stores_url_on_applied_rows(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    wb.writeback(lambda: [pr()], tmp_path)
    rows_by_id = rows(tmp_path)
    assert rows_by_id["L1"]["status"] == "applied" and rows_by_id["L1"]["pr_url"] == URL


def test_record_with_pr_ref_and_target_repo_builds_the_url(tmp_path):
    folder = tmp_path / "recs"
    folder.mkdir()
    (folder / "a.json").write_text(json.dumps({
        "lane": "learnings", "source_refs": ["pr:7", "L1"], "merged_sha": "abc1234", "target_repo": "o/r",
        "touched_paths": [support.FILE], "merged_at": "2026-10-02T00:00:00Z"}))
    assert wb.load_changes(folder)[0]["url"] == URL


def test_change_without_url_still_writes_back(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    payload = pr()
    del payload["url"]
    res = wb.writeback(lambda: [payload], tmp_path)
    assert res["applied"] == ["L1", "L2"]
    assert "pr_url" not in rows(tmp_path)["L1"]


# --- process-close flag --------------------------------------------------------------------------------------

def test_process_closed_rejected_rows_leave_the_rates(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, status="rejected", reason="old close", pr_process_close=True)
    assert rows(tmp_path)["L1"]["pr_process_close"] is True
    metrics = rate.lane_metrics(config.read_jsonl(tmp_path / UNIFIED))
    assert metrics["resolved"] == 0 and metrics["rejected"] == 0 and metrics["process_closed"] == 2


def test_reset_then_merged_on_normal_pr_clears_process_close(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, pr_process_close=True)
    assert rows(tmp_path)["L1"]["pr_process_close"] is True
    wb.writeback(lambda: [pr(number=8, url=URL.replace("7", "8"))], tmp_path)
    rows_by_id = rows(tmp_path)
    assert rows_by_id["L1"]["status"] == "applied" and "pr_process_close" not in rows_by_id["L1"]
    metrics = rate.lane_metrics(config.read_jsonl(tmp_path / UNIFIED))
    assert metrics["merged"] == 1 and metrics["process_closed"] == 0


def test_writeback_passes_no_process_close_on_normal_outcome(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, pr_process_close=True)
    wb.writeback(lambda: [pr()], tmp_path)
    assert "pr_process_close" not in rows(tmp_path)["L1"]


# --- cost and wall time in the digest ------------------------------------------------------------------------

def test_lane_cost_records_and_totals(tmp_path):
    cost_file = tmp_path / "cost.jsonl"
    lane_cost.record(0.25, path=cost_file)
    lane_cost.record(0.5, path=cost_file)
    lane_cost.record(None, path=cost_file)
    assert lane_cost.total(cost_file) == (0.75, 2)
    assert lane_cost.total(tmp_path / "missing.jsonl") == (0.0, 0)


def test_lane_cost_unwraps_claude_json_envelope(tmp_path, monkeypatch):
    cost_file = tmp_path / "cost.jsonl"
    monkeypatch.setenv(lane_cost.COST_FILE_ENV, str(cost_file))
    env = json.dumps({"type": "result", "result": "hello", "total_cost_usd": 0.125})
    assert lane_cost.unwrap(env) == "hello"
    assert lane_cost.total(cost_file) == (0.125, 1)


def test_lane_cost_unwrap_passes_plain_text_through(tmp_path, monkeypatch):
    monkeypatch.setenv(lane_cost.COST_FILE_ENV, str(tmp_path / "cost.jsonl"))
    assert lane_cost.unwrap("plain ok") == "plain ok"
    assert lane_cost.unwrap('{"a": 1}') == '{"a": 1}'


def test_format_run_stats():
    assert lane_cost.format_run_stats(754.2, 1.2345, 3) == "run: 12m34s wall, cost $1.23 (3 model calls)"
    assert lane_cost.format_run_stats(5, 0.0, 0) == "run: 5s wall, cost not recorded"
    assert lane_cost.format_run_stats(3600, 0.5, 1) == "run: 1h00m00s wall, cost $0.50 (1 model calls)"
