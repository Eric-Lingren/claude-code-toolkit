"""Tests for the skill-regression watcher banner, pill and Regression Queue pane."""
import json
import os
import stat
import sys
from pathlib import Path

import pytest

WATCHER_DIR = Path(__file__).resolve().parents[1] / "skill-regression-watcher"
sys.path.insert(0, str(WATCHER_DIR))
import regression_alerts  # noqa: E402
import regression_banner  # noqa: E402
import queue_view  # noqa: E402
import watcher  # noqa: E402

NOW = 1_800_000_000


@pytest.fixture
def root(tmp_path):
    run = tmp_path / "skills" / "improve-skill-benchmarks" / "runs" / "alpha"
    run.mkdir(parents=True)
    (run / "eval.json").write_text(json.dumps({"scenarios": [
        {"name": "a", "source_id": "1"}, {"name": "b", "source_id": "2"},
        {"name": "c"}, {"name": "d", "source_id": "3", "retired": True}]}))
    rec = {"skill": "alpha", "duration_ms": 120000, "model_usage": {
        "claude-sonnet-5": {"inputTokens": 1000, "outputTokens": 500},
        "claude-haiku-4": {"inputTokens": 200, "outputTokens": 100}}}
    (run / "run.log.jsonl").write_text(json.dumps(rec) + "\n")
    return str(tmp_path)


def test_banner_offers_exactly_three_buttons():
    assert regression_alerts.BUTTONS == ("Run all", "Skip", "Skip today")


def test_banner_alerter_receives_exactly_those_actions(tmp_path, monkeypatch):
    out = tmp_path / "args.txt"
    fake = tmp_path / "alerter"
    fake.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {out}\necho Later\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("SKILL_REGRESSION_WATCHER_ALERTER", str(fake))
    monkeypatch.setenv("SKILL_REGRESSION_WATCHER_HOME", str(tmp_path / "state"))
    started = []
    assert regression_banner.main(["--title", "T", "--message", "M"], runner=started.append) == 0
    args = out.read_text().splitlines()
    assert args[args.index("--actions") + 1] == "Run all,Skip,Skip today"
    assert started == []  # dismissed: nothing runs


def test_row_shows_cases_sonnet_haiku_and_minutes(root):
    [row] = queue_view.rows(["alpha"], root)
    assert row["cases"] == 2
    assert (row["sonnet"], row["haiku"], row["minutes"]) == (1500, 300, 2.0)
    text = queue_view.render([row])
    line = [l for l in text.splitlines() if "alpha" in l][0]
    for piece in ("2", "1,500", "300", "~2.0"):
        assert piece in line


def test_unmeasured_skill_row_says_so(root):
    [row] = queue_view.rows(["beta"], root)
    assert row["cases"] == 0 and row["sonnet"] is None
    assert "unmeasured" in queue_view.render([row])


def test_numbered_pick_runs_only_that_skill():
    shown = [{"pick": 1, "skill": "a"}, {"pick": 2, "skill": "b"}]
    ran = []
    queue_view.pick("2", shown, ran.append)
    assert ran == ["b"]


@pytest.mark.parametrize("line", ["x", "0", "run all", "12"])
def test_invalid_pick_runs_nothing(line):
    ran = []
    queue_view.pick(line, [{"pick": 1, "skill": "a"}], ran.append)
    assert ran == []


def test_render_alone_and_tick_start_nothing(tmp_path, monkeypatch, root):
    monkeypatch.setattr(queue_view, "spawn", lambda s: pytest.fail("run started"))
    monkeypatch.setattr(regression_alerts, "announce", lambda s: None)
    sp = str(tmp_path / "state.json")
    good = {"load5": 1.0, "cores": 8, "battery_percent": 80, "charging": False}
    assert watcher.tick(NOW, ["alpha"], good, sp) == ["alpha"]
    queue_view.render(queue_view.rows(["alpha"], root))


def test_banner_run_all_runs_each_prompted_skill(tmp_path):
    ran = []
    regression_banner.handle("Run all", ["a", "b"], ran.append, NOW, str(tmp_path / "s.json"))
    assert ran == ["a", "b"]


@pytest.mark.parametrize("answer", ["Later", "@CONTENTCLICKED", "", "@TIMEOUT"])
def test_banner_other_answers_start_nothing(tmp_path, answer):
    ran = []
    assert regression_banner.handle(answer, ["a"], ran.append, NOW, str(tmp_path / "s.json")) == []
    assert ran == []


def test_banner_skip_buttons_record_state(tmp_path):
    sp = str(tmp_path / "s.json")
    regression_banner.handle("Skip", ["a"], lambda s: pytest.fail("ran"), NOW, sp)
    regression_banner.handle("Skip today", ["b"], lambda s: pytest.fail("ran"), NOW, sp)
    st = watcher.load_state(sp)
    assert st["skip"] == ["a"] and "b" in st["skip_today"]


def test_spawn_sends_run_output_to_a_log_file(tmp_path, monkeypatch):
    monkeypatch.setattr(watcher.config, "STATE_DIR", str(tmp_path))
    seen = {}

    def fake_popen(cmd, **kw):
        seen.update(cmd=cmd, **kw)
        kw["stdout"].write(b"boom\n")

    monkeypatch.setattr(queue_view.subprocess, "Popen", fake_popen)
    queue_view.spawn("alpha")
    assert seen["cmd"] == watcher.run_command("alpha")
    assert seen["stdout"] is not queue_view.subprocess.DEVNULL
    assert seen["stderr"] is seen["stdout"]
    assert (tmp_path / "runs" / "alpha.log").read_bytes() == b"boom\n"


def test_pick_acts_on_shown_snapshot_not_live_state(tmp_path):
    path = str(tmp_path / "shown.json")
    queue_view.save_shown([{"skill": "a"}, {"skill": "b"}], path)
    shown = queue_view.load_shown(path)
    ran = []
    queue_view.pick("2", shown, ran.append)
    assert ran == ["b"]
    assert queue_view.load_shown(str(tmp_path / "none.json")) is None


def test_banner_runs_the_skills_it_was_given_in_order():
    ran = []
    regression_banner.handle("Run all", ["a", "b"], ran.append)
    assert ran == ["a", "b"]
