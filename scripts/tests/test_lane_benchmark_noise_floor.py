"""lane_benchmark noise floor: per-skill drop threshold from repeated scores, stored in benchmarks.json.

The runner is a fake: nothing here runs a model."""
import importlib.util
import json
from pathlib import Path

LANE = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("lane_benchmark_noise", LANE / "lane_benchmark.py")
lb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lb)


class FakeRunner:
    def __init__(self, scores):
        self.scores = list(scores)
        self.calls = []

    def __call__(self, skill, rev, timeout=None):
        self.calls.append((skill, rev))
        return self.scores[len(self.calls) - 1]


def test_spread_doubles_into_threshold(tmp_path):
    runner = FakeRunner([80, 82, 88])
    record = lb.calibrate("alpha", runner, "abc", 5, state_path=tmp_path / "benchmarks.json")
    assert record["threshold"] == 16
    assert len(runner.calls) == 3


def test_small_spread_gets_floor(tmp_path):
    record = lb.calibrate("alpha", FakeRunner([80, 81, 82]), "abc", 5, state_path=tmp_path / "benchmarks.json")
    assert record["threshold"] == 5
    record = lb.calibrate("beta", FakeRunner([80, 80, 80]), "abc", 5, state_path=tmp_path / "benchmarks.json")
    assert record["threshold"] == 5


def test_growth_of_three_recalibrates_growth_of_two_does_not(tmp_path):
    path = tmp_path / "benchmarks.json"
    lb.calibrate("alpha", FakeRunner([80, 82, 88]), "abc", 5, state_path=path)
    skipped = FakeRunner([70, 70, 70])
    kept = lb.calibrate("alpha", skipped, "abc", 7, state_path=path)
    assert skipped.calls == [] and kept["threshold"] == 16
    again = FakeRunner([70, 70, 70])
    fresh = lb.calibrate("alpha", again, "abc", 8, state_path=path)
    assert len(again.calls) == 3 and fresh["threshold"] == 5 and fresh["scenario_count"] == 8


def test_threshold_stored_per_skill_and_survives_reload(tmp_path):
    path = tmp_path / "benchmarks.json"
    lb.calibrate("alpha", FakeRunner([80, 82, 88]), "abc", 5, state_path=path)
    lb.calibrate("beta", FakeRunner([50, 50, 51]), "abc", 6, state_path=path)
    stored = json.loads(path.read_text())["thresholds"]
    assert stored["alpha"]["threshold"] == 16 and stored["beta"]["threshold"] == 5
    assert lb.load_thresholds(path) == stored


def test_pr_records_save_keeps_thresholds(tmp_path):
    path = tmp_path / "benchmarks.json"
    lb.calibrate("alpha", FakeRunner([80, 82, 88]), "abc", 5, state_path=path)
    lb._save(path, {"7": {"status": "scored"}})
    assert lb.load_thresholds(path)["alpha"]["threshold"] == 16
    assert "7" in lb.load_records(path)


def test_unscored_run_stores_nothing(tmp_path):
    path = tmp_path / "benchmarks.json"
    assert lb.calibrate("alpha", FakeRunner([80, None, 88]), "abc", 5, state_path=path) is None
    assert lb.load_thresholds(path) == {}


def test_is_drop_boundary_is_inclusive():
    assert lb.is_drop(80, 75, 5)
    assert lb.is_drop(80, 70, 5)
    assert not lb.is_drop(80, 75.5, 5)
