"""lane_status with no flag: prints the exit bar line and the digest log path, offline.

State dir is the per-test LANE_STATE_DIR (conftest)."""
import importlib.util
from pathlib import Path

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_status_test", lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ls = _load("lane_status")


def test_main_prints_the_exit_bar_and_the_digest_log_path(capsys):
    assert ls.main() == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [ls.exit_bar.render_line(),
                   f"digest log: {Path(ls.tick_record.state_dir()) / ls.config.DIGEST_LOG_FILE}"]


def test_main_ignores_a_leftover_status_file(capsys):
    state = Path(ls.tick_record.state_dir())
    state.mkdir(parents=True, exist_ok=True)
    (state / "status.json").write_text('{"last_tick": "T", "invariants": {"ok": false}}')
    assert ls.main() == 0
    out = capsys.readouterr().out
    assert "last tick" not in out and "invariants" not in out.lower()


def test_commit_drops_skips_a_drop_whose_change_was_reverted():
    drop = {"dropped": True, "status": "scored", "target": "s", "before": 3, "after": 1, "delta": -2}
    commits = {"abc123": dict(drop), "def456": dict(drop)}
    records = [{"change_id": "C1", "merged_sha": "abc123"}]
    assert len(ls.commit_drops(commits, records)) == 2
    records.append({"change_id": "R1", "source_refs": ["branch:revert/C1"]})
    out = ls.commit_drops(commits, records)
    assert [d["commit"] for d in out] == ["def456"]
    assert out[0]["revert"].startswith("git revert --no-edit")
