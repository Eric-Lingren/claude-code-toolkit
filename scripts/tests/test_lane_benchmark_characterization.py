"""Characterization of lane_benchmark candidates, noise floor and drop logic on fixed score inputs.

Pins behavior that must not change when the score source changes (model-written line to scripted score).
Runners are fakes; nothing here runs a model."""
import json
from pathlib import Path

from test_lane_benchmark import Runner, lb, pr, run

LANE = Path(__file__).resolve().parent.parent / "learnings-lane"


def test_drop_boundary_is_inclusive_at_the_default_points(tmp_path):
    points = lb.config.BENCHMARK_DROP_POINTS
    out = run([pr(1)], Runner(before=80, after=80 - points), tmp_path)
    assert out["records"][0]["dropped"]
    out = run([pr(2, sha="b" * 40, ids=("L2",))], Runner(before=80, after=80 - points + 1), tmp_path, applied=("L2",))
    assert not out["records"][0]["dropped"]


def test_drop_line_carries_a_revert_command_and_improvement_does_not(tmp_path):
    out = run([pr(1)], Runner(before=90, after=60), tmp_path)
    lines = "\n".join(lb.render(out["records"]))
    assert "SCORE DROP" in lines and "lane-revert-pr.sh" in lines
    out = run([pr(2, sha="b" * 40, ids=("L2",))], Runner(before=60, after=90), tmp_path, applied=("L2",))
    assert "SCORE DROP" not in "\n".join(lb.render(out["records"]))


def test_candidates_only_merged_skill_prs_with_applied_ids(tmp_path):
    runner = Runner()
    listing = [pr(1, state="OPEN", sha=None), pr(2, ids=("OLD",)), pr(3, sha="c" * 40, ids=("L3",))]
    out = run(listing, runner, tmp_path, applied=("L3",))
    assert [rec["pr"] for rec in out["records"]] == [3]
    assert len(runner.calls) == 2


class Seq:
    def __init__(self, scores):
        self.scores = list(scores)

    def __call__(self, skill, rev, timeout=None):
        return self.scores.pop(0)


def test_noise_floor_threshold_is_twice_the_spread_with_a_floor(tmp_path):
    path = tmp_path / "benchmarks.json"
    assert lb.calibrate("a", Seq([70, 75, 80]), "abc", 5, state_path=path)["threshold"] == 20
    assert lb.calibrate("b", Seq([70, 71, 72]), "abc", 5, state_path=path)["threshold"] == lb.config.BENCHMARK_DROP_POINTS
    assert json.loads(path.read_text())["thresholds"]["a"]["threshold"] == 20


def test_commit_drop_uses_the_stored_noise_floor(tmp_path):
    path = tmp_path / "benchmarks.json"
    lb.calibrate("a", Seq([70, 75, 80]), "abc", 5, state_path=path)
    committed = lambda repo, sha, skill: json.dumps({"scenarios": [{}] * 5})  # noqa: E731
    for after, dropped in ((62, False), (60, True)):  # floor is 20 points
        scores = {"x^": 80, "x": after}
        rec = lb.score_commit("a", "x", ".", runner_factory=lambda repo, ev: (lambda s, rev, timeout=None: scores[rev]),
                              state_path=path, read_committed=committed)
        assert rec["status"] == "scored" and rec["threshold"] == 20 and rec["dropped"] is dropped


def test_no_model_written_benchmark_score_anywhere_in_the_lane():
    offenders = [str(path) for path in LANE.rglob("*")
                 if path.is_file() and path.suffix in {".py", ".sh", ".md", ".json"} and "BENCHMARK_SCORE" in path.read_text()]
    assert offenders == []
    assert not hasattr(lb, "SCORE_RE") and not hasattr(lb, "parse_score")
