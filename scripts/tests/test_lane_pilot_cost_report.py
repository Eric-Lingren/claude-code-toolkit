"""pilot_cost_report: per-step and per-model totals, to-seed comparison rows and note, missing model kept as unknown."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("pilot_cost_report_t", HERE.parent / "learnings-lane" / "pilot_cost_report.py")
pcr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pcr)


def write(path, recs):
    path.write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    return path


def logs(tmp_path):
    lane = write(tmp_path / "lane.jsonl", [{"usd": 1.0, "model": "opus"}, {"usd": 0.5, "model": "opus"},
                                           {"usd": 0.25, "model": "haiku"}])
    usage = write(tmp_path / "usage.jsonl", [
        {"model": "opus", "usage": {"input_tokens": 100, "output_tokens": 50}, "cost_usd": 2.0, "duration_ms": 60000},
        {"model": "haiku", "usage": {"input_tokens": 10, "cache_read_input_tokens": 90}, "cost_usd": 0.1, "duration_ms": 30000},
    ])
    return lane, usage


def test_per_step_and_model_totals(tmp_path):
    lane, usage = logs(tmp_path)
    rows = pcr.collect(lane, usage)
    assert rows[("lane", "opus")]["calls"] == 2 and rows[("lane", "opus")]["usd"] == 1.5
    assert rows[("lane", "haiku")]["usd"] == 0.25
    assert rows[("gate", "opus")] == {"calls": 1, "usd": 2.0, "tokens": 150, "seconds": 60.0}
    assert rows[("gate", "haiku")]["tokens"] == 100
    report = pcr.build_report("demo", lane, usage)
    assert "| lane | 3 | 1.75 | 0 | 0.0 |" in report
    assert "| gate | 2 | 2.10 | 250 | 1.5 |" in report
    assert "| gate / opus | 1 | 2.00 | 150 | 1.0 |" in report


def test_report_has_to_seed_rows_and_note(tmp_path):
    lane, usage = logs(tmp_path)
    report = pcr.build_report("demo", lane, usage)
    for text in ("| 62 |", "about 75 (API prices)", "| 123 |", "| 24.51 |", "| 44 |", "| 50.89 |", "about 282k", "| 1.16 |"):
        assert text in report
    assert "agents and models differ" in report


def test_missing_model_reported_as_unknown(tmp_path):
    lane = write(tmp_path / "lane.jsonl", [{"usd": 0.4}, {"usd": 0.1, "model": None}])
    usage = write(tmp_path / "usage.jsonl", [{"usage": {"input_tokens": 5}, "cost_usd": 0.2}])
    rows = pcr.collect(lane, usage)
    assert rows[("lane", "unknown model")]["calls"] == 2
    assert rows[("gate", "unknown model")]["calls"] == 1
    assert "| lane / unknown model | 2 | 0.50 |" in pcr.build_report("demo", lane, usage)


def test_main_writes_markdown(tmp_path):
    lane, usage = logs(tmp_path)
    out = tmp_path / "runs" / "demo" / "pilot-cost.md"
    assert pcr.main(["--skill", "demo", "--lane-log", str(lane), "--usage-log", str(usage), "--out", str(out)]) == 0
    assert out.read_text().startswith("# Pilot cost: demo")
