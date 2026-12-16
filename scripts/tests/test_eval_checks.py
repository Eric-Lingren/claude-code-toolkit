"""Characterization tests for the existing eval judge path (docs the iteration runner follows).

These cover the judge path and hold with or without the scripted `check` field.
"""
import re
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent.parent / "skills" / "improve-skill-benchmarks"
RES = SKILL / "resources"


def _read(name):
    return (RES / name).read_text()


def test_judge_prompt_is_one_judge_per_cell_with_pass_fail_reply():
    text = _read("judge-prompt.md")
    assert "spawn 3 judges per cell" in text
    assert 'Reply ONLY with JSON: {"reason": "one sentence", "pass": true|false}' in text
    assert "Every answer MUST include the reason, and the reason comes before the verdict." in text
    assert "never sees SKILL.md" in text


def test_runner_prompt_runs_three_judges_and_majority_votes():
    text = _read("iteration-runner-prompt.md")
    assert "run 3 independent judge evaluations" in text
    assert "Do not count the votes yourself" in text
    assert "eval_score.py" in text
    assert "cell_scores" in text and "failure_reasons" in text


def test_scores_schema_records_judge_scores_per_cell():
    text = _read("scores-json-schema.md")
    assert '"judge_scores": [100, 100, 0]' in text
    assert re.search(r'"reason": "null or failure reason"', text)
