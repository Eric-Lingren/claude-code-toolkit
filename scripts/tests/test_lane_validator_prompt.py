"""Validator prompt file (validator_prompt.md) must be fully substituted by validator_stage.fill."""
import importlib.util
import re
from pathlib import Path

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("validator_stage", lane_dir / "validator_stage.py")
hr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hr)


def test_validator_prompt_fully_filled():
    template = hr.VALIDATOR_PROMPT.read_text()
    keys = ("id", "improves", "improves_type", "problem", "lesson", "fix")
    values = {field: "X" for field in keys}
    values["path_candidates"] = "/p/a.md"
    values["requirements"] = "[]"
    filled = hr.fill(template, values)
    assert "/p/a.md" in filled
    assert not re.findall(r"\{[a-z_]+(?:\s[^{}\n]*)?\}", filled)
