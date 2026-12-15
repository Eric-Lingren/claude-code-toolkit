"""lane_benchmark.applicable_kinds: kinds_applying filters the run's kinds; untagged benchmarks keep None."""
import importlib.util
from pathlib import Path

LANE = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("lane_benchmark_applicable_under_test", LANE / "lane_benchmark.py")
lb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lb)


def _cases(*kinds):
    return [{"id": "c", "assertions": [{"correction_kind": k, "result": True} for k in kinds]}]


def _rows(n_grounding, n_accuracy):
    base = {"improves": "s", "improves_type": "skill"}
    return ([dict(base, problem="fabricated a claim") for _ in range(n_grounding)]
            + [dict(base, problem="wrong answer given") for _ in range(n_accuracy)])


def test_all_none_stays_applicable():
    assert lb.applicable_kinds("s", _cases(None, None), rows=[]) == {None}


def test_mixed_kinds_keep_only_kinds_applying():
    got = lb.applicable_kinds("s", _cases("grounding", "accuracy", None), rows=_rows(3, 2))
    assert got == {"grounding"}


def test_mixed_kinds_none_applying_is_empty():
    assert lb.applicable_kinds("s", _cases("grounding", None), rows=_rows(2, 0)) == set()
