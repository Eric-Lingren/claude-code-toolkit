import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pr-revise-watcher"))
import config  # noqa: E402
import report  # noqa: E402
import revise_events as ev  # noqa: E402
import run_supervision  # noqa: E402


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(tmp_path))
    runs = str(tmp_path / "runs")
    monkeypatch.setattr(config, "RUNS_DIR", runs)
    monkeypatch.setattr(config, "EVENT_LOG", str(tmp_path / "events.jsonl"))
    return runs


def test_main_empty_log_prints_no_runs(tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch)
    assert report.main([]) == 0
    out = capsys.readouterr().out
    assert "(no runs)" in out
    assert "Timeouts: 0  Failures (other): 0" in out


def test_main_json_reports_failed_run_and_pipeline_step(tmp_path, monkeypatch, capsys):
    runs = _isolate(tmp_path, monkeypatch)
    ev.emit(ev.RUN_STARTED, "o/r", 7, "req1")
    ev.emit(ev.RUN_FAILED, "o/r", 7, "req1")
    out_dir = os.path.join(run_supervision.run_dir(runs, "req1"), config.PIPELINE_SUBDIR)
    os.makedirs(out_dir)
    with open(os.path.join(out_dir, "run.json"), "w", encoding="utf-8") as fh:
        json.dump({"duration_s": 12, "failures": [{"step": "collect"}]}, fh)

    assert report.main(["--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert [r["request_id"] for r in rep["runs"]] == ["req1"]
    assert rep["runs"][0]["state"] == "failed"
    assert rep["runs"][0]["duration_s"] == 12
    assert rep["failures"] == 1
    assert rep["failures_by_step"] == {"collect": 1}


def test_main_filters_by_repo_and_pr(tmp_path, monkeypatch, capsys):
    _isolate(tmp_path, monkeypatch)
    ev.emit(ev.RUN_STARTED, "o/r", 1, "a")
    ev.emit(ev.RUN_STARTED, "o/r", 2, "b")
    assert report.main(["--repo", "o/r", "--pr", "2", "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert [r["request_id"] for r in rep["runs"]] == ["b"]
