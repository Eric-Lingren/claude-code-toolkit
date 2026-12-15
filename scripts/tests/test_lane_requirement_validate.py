"""Per-requirement validation: closed verdict enum, already_present needs a verified quote, verdicts keyed by requirement_id."""
import importlib.util
import json
from pathlib import Path

import pytest

from lane_stage_run import run_stages

d = Path(__file__).resolve().parent.parent / "learnings-lane"


def load(name):
    spec = importlib.util.spec_from_file_location(name, d / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


rv = load("requirement_verdicts")
hr = load("validator_stage")

ROW = {"id": "L1", "improves": "demo", "improves_type": "skill", "problem": "p", "lesson": "l", "fix": "f",
       "requirements": [{"requirement_id": "R1", "text": "a", "source_quote": "a"},
                        {"requirement_id": "R2", "text": "b", "source_quote": "b"}]}


def res(*verdicts):
    return {"id": "L1", "verdicts": list(verdicts)}


def test_unknown_verdict_kind_raises_not_stale():
    with pytest.raises(rv.VerdictError, match="unknown verdict kind"):
        rv.normalize(ROW, res({"requirement_id": "R1", "verdict": "stale", "reason": "x"},
                              {"requirement_id": "R2", "verdict": "valid", "file_path": "f"}))


def test_unknown_kind_in_the_stages_is_an_error(monkeypatch):
    monkeypatch.setattr(hr, "validate", lambda row: res({"requirement_id": "R1", "verdict": "bogus"},
                                                        {"requirement_id": "R2", "verdict": "bogus"}))
    with pytest.raises(hr.requirement_verdicts.VerdictError):
        run_stages(hr, {"id": "c1", "target": "demo", "learning_ids": ["L1"], "root_cause": "r", "fix": "f"},
                       {"L1": ROW}, ".")


def test_already_present_without_quote_rejected(tmp_path):
    f = tmp_path / "a.md"
    f.write_text("hello world\n")
    v = {"requirement_id": "R1", "verdict": "already_present", "file_path": str(f)}
    assert rv.check_already_present(v)["ok"] is False
    assert rv.check_already_present(dict(v, quote="  "))["ok"] is False


def test_already_present_quote_absent_from_file_rejected(tmp_path):
    f = tmp_path / "a.md"
    f.write_text("hello world\n")
    r = rv.check_already_present({"verdict": "already_present", "file_path": str(f), "quote": "goodbye"})
    assert r["ok"] is False and "not found" in r["reason"]


def test_already_present_quote_in_file_accepted(tmp_path):
    f = tmp_path / "a.md"
    f.write_text("hello world\n")
    assert rv.check_already_present({"verdict": "already_present", "file_path": str(f), "quote": "hello world"})["ok"]


def test_requirement_coverage_enforced():
    with pytest.raises(rv.VerdictError, match="R2"):
        rv.normalize(ROW, res({"requirement_id": "R1", "verdict": "valid", "file_path": "f"}))
    with pytest.raises(rv.VerdictError, match="R9"):
        rv.normalize(ROW, res({"requirement_id": "R1", "verdict": "valid"}, {"requirement_id": "R2", "verdict": "valid"},
                              {"requirement_id": "R9", "verdict": "valid"}))


def test_flat_verdict_applies_to_every_requirement():
    out = rv.normalize(ROW, {"id": "L1", "verdict": "valid", "file_path": "f"})
    assert [v["requirement_id"] for v in out] == ["R1", "R2"]


def test_stages_record_a_verdict_per_requirement(tmp_path, monkeypatch):
    f = tmp_path / "a.md"
    f.write_text("alpha rule here\n")
    monkeypatch.setattr(hr, "contained_target", lambda row, fp, repo: Path(fp))
    monkeypatch.setattr(hr, "pmap", lambda fn, items: [fn(i) for i in items])
    monkeypatch.setattr(hr, "validate", lambda row: res(
        {"requirement_id": "R1", "verdict": "already_present", "reason": "there", "file_path": str(f), "quote": "alpha rule"},
        {"requirement_id": "R2", "verdict": "already_present", "reason": "there", "file_path": str(f), "quote": "not in file"}))
    entry, vs = run_stages(hr, {"id": "c1", "target": "demo", "learning_ids": ["L1"], "root_cause": "r", "fix": "f"},
                               {"L1": ROW}, str(tmp_path))
    by = {v["requirement_id"]: v for v in vs}
    assert set(by) == {"R1", "R2"}
    assert by["R1"]["verdict"] == "stale" and by["R1"]["quote"] == "alpha rule"
    assert by["R2"]["verdict"] == "needs-human-review" and "already_present" in by["R2"]["reason"]
    assert entry["status"] == "no-change"


def test_validator_prompt_file_next_to_scripts():
    assert (d / "validator_prompt.md").is_file()
