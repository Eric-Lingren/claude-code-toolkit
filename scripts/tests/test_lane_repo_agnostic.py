"""Shared-target drafts stay repo-agnostic: drafter_prompt.md says so and requirement_drafter flags source-repo names."""
import importlib.util
import json
from pathlib import Path

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("requirement_drafter_agnostic_under_test", lane_dir / "requirement_drafter.py")
rd = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rd)

ROW = {"id": "L9", "improves": "demo", "improves_type": "skill",
       "problem": "In the app, SaveCell lost edits when clicked twice.",
       "lesson": "Disable the control while a save is in flight.",
       "fix": "Add a rule: disable SaveCell while saving.",
       "evidence": [{"source": "transcript", "ref": "r", "quote": "the useSaveCell hook never reset"}]}
DOC = "# Skill\nline one\nline two\n"
BAD = json.dumps({"outcome": "edit", "old_text": "line two", "new_text": "line two\nDisable SaveCell while a save runs."})
CLEAN = json.dumps({"outcome": "edit", "old_text": "line two", "new_text": "line two\nDisable the control while a save runs."})


def run_item(tmp_path, monkeypatch, target_rel, answers, content=DOC):
    """draft_requirement for (ROW, res); the shared root is tmp_path/shared and the target is tmp_path/target_rel."""
    monkeypatch.setenv("LANE_SHARED_ROOT", str(tmp_path / "shared"))
    target = tmp_path / target_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    seen, it = [], iter(answers)

    def fn(item, text, feedback):
        seen.append(feedback)
        return next(it)

    item = (ROW, {"file_path": str(target), "requirement_id": "R1"})
    return rd.draft_requirement(fn, item, content), seen


def test_drafter_prompt_has_the_repo_agnostic_instruction():
    text = (lane_dir / "drafter_prompt.md").read_text()
    assert "repo-agnostic" in text and "drop the source repo's component and variable names" in text


def test_shared_target_draft_with_source_repo_name_is_flagged(tmp_path, monkeypatch):
    res, seen = run_item(tmp_path, monkeypatch, "shared/skills/demo/SKILL.md", [BAD, BAD])
    assert res["status"] == "not_done" and res["reason"].startswith("repo_specific_terms") and "SaveCell" in res["reason"]
    assert seen[0] is None and "SaveCell" in seen[1]


def test_same_draft_without_the_name_passes(tmp_path, monkeypatch):
    res, seen = run_item(tmp_path, monkeypatch, "shared/skills/demo/SKILL.md", [CLEAN])
    assert res["status"] == "edit" and seen == [None]


def test_flagged_draft_is_retried_once_then_accepted_when_name_dropped(tmp_path, monkeypatch):
    res, _ = run_item(tmp_path, monkeypatch, "shared/skills/demo/SKILL.md", [BAD, CLEAN])
    assert res["status"] == "edit" and "SaveCell" not in res["new_text"]


def test_repo_local_target_is_not_flagged(tmp_path, monkeypatch):
    res, seen = run_item(tmp_path, monkeypatch, "otherrepo/CLAUDE.md", [BAD])
    assert res["status"] == "edit" and seen == [None]


def test_name_the_file_already_holds_is_not_flagged(tmp_path, monkeypatch):
    res, _ = run_item(tmp_path, monkeypatch, "shared/skills/demo/SKILL.md", [BAD], content=DOC + "SaveCell is documented.\n")
    assert res["status"] == "edit"


def test_all_caps_acronym_is_not_flagged(tmp_path, monkeypatch):
    """JSON, API, README, HTTP2 are not camelCase/PascalCase identifiers; only SaveCell is."""
    row = dict(ROW, problem="The JSON, API, README and HTTP2 handling broke when SaveCell saved.")
    acronyms = json.dumps({"outcome": "edit", "old_text": "line two",
                           "new_text": "line two\nValidate the JSON, API, README and HTTP2 paths."})
    monkeypatch.setenv("LANE_SHARED_ROOT", str(tmp_path / "shared"))
    target = tmp_path / "shared/skills/demo/SKILL.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(DOC)
    seen = []

    def fn(item, text, feedback):
        seen.append(feedback)
        return acronyms

    item = (row, {"file_path": str(target), "requirement_id": "R1"})
    res = rd.draft_requirement(fn, item, DOC)
    assert res["status"] == "edit" and seen == [None]
    assert rd.repo_specific_terms(item, DOC, "JSON API README HTTP2 SaveCell") == ["SaveCell"]
