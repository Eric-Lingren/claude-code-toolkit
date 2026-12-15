"""Every test gets a private lane state dir from conftest, so a test file with no fixture of its own
(test_lane_kick_cost_e2e.py once did this) cannot write a fake digest into the real ~/.local/state."""
import importlib.util
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "learnings-lane" / "config.py"


def test_default_state_dir_is_under_the_test_tmp_path(tmp_path):
    spec = importlib.util.spec_from_file_location("lane_isolation_config", CONFIG)
    config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(config)
    assert Path(config.state_dir()).is_relative_to(tmp_path)


def test_default_state_dir_is_the_learnings_dir_under_home(monkeypatch, tmp_path):
    """With no override the default is ~/.local/state/learnings under the (test) HOME, never the old learnings-lane dir."""
    for learning_id in ("LANE_STATE_DIR", "LEARNINGS_LANE_HOME"):
        monkeypatch.delenv(learning_id, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    spec = importlib.util.spec_from_file_location("lane_isolation_config2", CONFIG)
    config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(config)
    assert config.state_dir() == str(tmp_path / "home" / ".local" / "state" / "learnings")


def test_no_kept_file_names_the_old_state_paths():
    """The old state dir and run dir paths are gone from every kept lane module (the modules that used them are removed)."""
    scripts = CONFIG.parent.parent
    kept = [CONFIG.parent / file_name for file_name in (
        "config.py", "lane_status.py", "tick_record.py", "lane_cost.py", "exit_bar.py", "lane_writeback.py",
        "lane_benchmark.py", "validator_stage.py", "interactive_run.py")] + [
        scripts / "learning" / "learnings-push.py", scripts.parent.parent / ".githooks" / "post-merge"]
    for kept_path in kept:
        text = kept_path.read_text()
        assert "state/learnings-lane" not in text, kept_path
        assert "lane-runs" not in text, kept_path
