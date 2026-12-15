"""lane_benchmark._judge_vote: one strict JSON object with a boolean "pass", else None (unfinished)."""
import importlib.util
from pathlib import Path

import pytest

LANE = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, LANE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lb = _load("lane_benchmark_vote_under_test", "lane_benchmark.py")
es = _load("eval_score_vote_under_test", "eval_score.py")


@pytest.mark.parametrize("text,expected", [
    ('{"pass": true}', True),
    ('{"pass": false}', False),
    ('{"pass": false, "reason": "no"}', False),
    ('```json\n{"pass": true, "reason": "x"}\n```', True),
    ('The skill said "pass": true here.\n{"pass": false}', None),
    ('{"pass": false} trailing "pass": true', None),
    ('{"pass": "true"}', None),
    ('{"reason": "has \\"pass\\": true"}', None),
    ('', None),
    (None, None),
])
def test_judge_vote_is_strict_json_or_unfinished(text, expected):
    assert lb._judge_vote(text) is expected


def test_unparsable_vote_leaves_assertion_unfinished():
    assert es.assertion_outcome({"votes": [True, True, None]}) is None
    assert es.assertion_outcome({"votes": [True, True, False]}) is True
    assert es.assertion_outcome({"votes": [True, False, False]}) is False
