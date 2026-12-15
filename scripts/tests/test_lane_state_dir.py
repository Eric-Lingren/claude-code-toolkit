"""One lane state dir: LANE_STATE_DIR env > LEARNINGS_LANE_HOME env > default, shared by every lane module."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, lane_dir / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


config = _load("state_dir_config", "config.py")
tick_record = _load("state_dir_tick_record", "tick_record.py")

ENVS = ("LANE_STATE_DIR", "LEARNINGS_LANE_HOME")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for env_var in ENVS:
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _cli(*args):
    return subprocess.run([sys.executable, str(lane_dir / "config.py"), *args], capture_output=True, text=True, check=True)


def test_default_is_local_state_dir():
    assert config.state_dir() == os.path.expanduser(config.DEFAULT_STATE_DIR)
    assert config.state_dir() == os.path.join(os.environ["HOME"], ".local", "state", "learnings")
    assert config.DEFAULT_STATE_DIR == "~/.local/state/learnings"


def test_default_does_not_touch_the_old_learnings_lane_dir():
    # The data move out of ~/.local/state/learnings-lane is a human follow-up; the code must never read or write there.
    assert "learnings-lane" not in config.state_dir()
    assert "lane-runs" not in config.state_dir()


def test_learnings_lane_home_beats_default(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNINGS_LANE_HOME", str(tmp_path / "home-dir"))
    assert config.state_dir() == str(tmp_path / "home-dir")


def test_lane_state_dir_beats_learnings_lane_home(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNINGS_LANE_HOME", str(tmp_path / "home-dir"))
    monkeypatch.setenv("LANE_STATE_DIR", str(tmp_path / "state-dir"))
    assert config.state_dir() == str(tmp_path / "state-dir")


def test_empty_override_is_ignored(monkeypatch, tmp_path):
    monkeypatch.setenv("LANE_STATE_DIR", "")
    monkeypatch.setenv("LEARNINGS_LANE_HOME", str(tmp_path / "home-dir"))
    assert config.state_dir() == str(tmp_path / "home-dir")


def test_tilde_in_override_is_expanded(monkeypatch):
    monkeypatch.setenv("LANE_STATE_DIR", "~/lane-x")
    assert config.state_dir() == os.path.expanduser("~/lane-x")


def test_env_read_at_call_time_not_import(monkeypatch, tmp_path):
    before = config.state_dir()
    monkeypatch.setenv("LANE_STATE_DIR", str(tmp_path / "later"))
    assert config.state_dir() == str(tmp_path / "later") != before


def test_old_duplicate_constants_are_gone():
    assert not hasattr(config, "LOCK_STATE_DIR")
    assert not hasattr(config, "LANE_STATE_DIR")


@pytest.mark.parametrize("env", ["LANE_STATE_DIR", "LEARNINGS_LANE_HOME"])
def test_cli_state_dir_matches_python(monkeypatch, tmp_path, env):
    monkeypatch.setenv(env, str(tmp_path / "cli"))
    assert _cli("state-dir").stdout.strip() == str(tmp_path / "cli")


def test_cli_state_dir_precedence(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNINGS_LANE_HOME", str(tmp_path / "h"))
    monkeypatch.setenv("LANE_STATE_DIR", str(tmp_path / "s"))
    assert _cli("state-dir").stdout.strip() == str(tmp_path / "s")


@pytest.mark.parametrize("env", ["LANE_STATE_DIR", "LEARNINGS_LANE_HOME", None])
def test_digest_log_lives_in_the_state_dir(monkeypatch, tmp_path, env):
    expected = tmp_path / "lane"
    if env:
        monkeypatch.setenv(env, str(expected))
    else:
        expected = Path(os.path.expanduser(config.DEFAULT_STATE_DIR))
    assert tick_record.state_dir() == expected

    tick_record.append_digest(tick_record.state_dir() / config.DIGEST_LOG_FILE, ["x"])
    assert (expected / config.DIGEST_LOG_FILE).read_text().endswith(" x\n")


def test_benchmark_reminder_hook_default_matches_config():
    # The hook copies the default so its shell short-circuit never starts Python; the copy must not drift.
    hook = (lane_dir.parent.parent / "hooks" / "benchmark-reminder.sh").read_text()
    assert f"$HOME/{config.DEFAULT_STATE_DIR[2:]}" in hook
