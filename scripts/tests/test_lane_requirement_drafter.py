"""Typed one-requirement-at-a-time drafter (requirement_drafter.py) and its wiring in validator_stage.draft_stage.

#143 finding (7 diff_did_not_apply failures): the raw-diff drafter drafted every learning of a file in parallel
against the SAME base text, then applied the diffs one after another. A diff whose context or removed lines were
changed by an earlier diff no longer anchored. The old path was pinned by a characterization test before this
change (second of two overlapping diffs came back draft-failed / diff_did_not_apply). Drafting requirements of one
file in sequence, each seeing the earlier edits, removes the cause; test_second_requirement_sees_first_edit below
is the regression.
"""
import importlib.util
import json
import subprocess
import threading
import time
from pathlib import Path

import pytest

from lane_stage_run import run_stages

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def load(name):
    spec = importlib.util.spec_from_file_location(name, lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rd = load("requirement_drafter")
hr = load("validator_stage")
config = load("config")

ROW = {"id": "L1", "improves": "demo", "improves_type": "skill", "problem": "p", "lesson": "l", "fix": "f"}


def edit(old, new):
    return json.dumps({"outcome": "edit", "old_text": old, "new_text": new})


def run_one(answers, content="# A\nline one\nline two\n"):
    """draft_requirement with a scripted drafter; returns (result, feedbacks seen)."""
    seen = []
    it = iter(answers)

    def fn(item, text, feedback):
        seen.append(feedback)
        return next(it)

    return rd.draft_requirement(fn, ("row", "res"), content), seen


# --- edit ---------------------------------------------------------------------
def test_edit_matching_once_applies():
    res, seen = run_one([edit("line two", "line two\nadded")])
    assert res["status"] == "edit" and res["new_content"] == "# A\nline one\nline two\nadded\n"
    assert seen == [None]


@pytest.mark.parametrize("old", ["nowhere", "line"])  # 0 matches, 2+ matches
def test_bad_match_retries_once_with_script_error_then_not_done(old):
    res, seen = run_one([edit(old, "x"), edit(old, "x")])
    assert res["status"] == "not_done" and "old_text_no_unique_match" in res["reason"]
    assert len(seen) == 2 and seen[0] is None and "expected exactly 1" in seen[1]


def test_bad_match_then_good_retry_applies():
    res, seen = run_one([edit("line", "x"), edit("line one", "ONE")])
    assert res["status"] == "edit" and res["new_content"] == "# A\nONE\nline two\n"
    assert "2 matches" in seen[1]


def test_retry_prompt_carries_the_script_error():
    prompt = rd.build_prompt(ROW, {"requirement_id": "R1", "text": "t"}, {"verdict": "valid"}, "f.md", "body {id}", "old text has 0 matches")
    assert "old text has 0 matches" in prompt and "body {id}" in prompt and "R1" in prompt


# --- already_present ------------------------------------------------------------
def test_already_present_with_confirmed_quote():
    res, _ = run_one([json.dumps({"outcome": "already_present", "quote": "line one"})])
    assert res["status"] == "already_present" and res["quote"] == "line one"


def test_already_present_with_unconfirmed_quote_is_failure():
    res, seen = run_one([json.dumps({"outcome": "already_present", "quote": "not in the file"})])
    assert res["status"] == "not_done" and "quote not confirmed" in res["reason"]
    assert len(seen) == 1


# --- cannot_do ------------------------------------------------------------------
@pytest.mark.parametrize("code", config.CANNOT_DO_REASONS)
def test_cannot_do_accepts_every_code_in_the_closed_set(code):
    res, _ = run_one([json.dumps({"outcome": "cannot_do", "reason": code})])
    assert res == {"status": "cannot_do", "reason": code}


@pytest.mark.parametrize("code", ["because", "", None, 3])
def test_cannot_do_rejects_codes_outside_the_set(code):
    res, _ = run_one([json.dumps({"outcome": "cannot_do", "reason": code})])
    assert res["status"] == "not_done"


# --- malformed / missing output is a failure --------------------------------------
@pytest.mark.parametrize("raw", [
    "", "no json here", "[]", "{}", '{"outcome": "rewrite"}', '{"outcome": "edit"}',
    '{"outcome": "edit", "old_text": "line one"}', '{"outcome": "edit", "old_text": "", "new_text": "x"}',
    '{"outcome": "edit", "old_text": "line one", "new_text": "line one"}',
    '{"outcome": "already_present"}', None, 7,
])
def test_malformed_or_missing_output_is_never_a_pass(raw):
    res, _ = run_one([raw])
    assert res["status"] == "not_done" and res["reason"]


def test_fenced_json_is_accepted():
    res, _ = run_one(["```json\n" + edit("line two", "z") + "\n```"])
    assert res["status"] == "edit"


# --- sequence per file, parallel across files -------------------------------------
def test_second_requirement_sees_first_edit():
    seen_contents = []

    def fn(item, content, feedback):
        seen_contents.append(content)
        return edit("line one", "ONE") if item == "r1" else edit("ONE", "ONE!")

    results, final = rd.draft_file(fn, "# A\nline one\nline two\n", ["r1", "r2"])
    assert seen_contents == ["# A\nline one\nline two\n", "# A\nONE\nline two\n"]
    assert [result["status"] for _, result in results] == ["edit", "edit"]
    assert final == "# A\nONE!\nline two\n"


def test_not_done_requirement_leaves_content_for_the_next():
    answers = {"r1": "garbage", "r2": edit("line two", "2")}
    results, final = rd.draft_file(lambda item, content, feedback: answers[item], "# A\nline two\n", ["r1", "r2"])
    assert [result["status"] for _, result in results] == ["not_done", "edit"]
    assert final == "# A\n2\n"


def make_repo(tmp_path, names=("a.md",)):
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in names:
        (repo / name).write_text(f"# {name}\nline one\nline two\n")
    for git_args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
              ["add", "."], ["commit", "-qm", "init"]):
        subprocess.run(["git", *git_args], cwd=repo, check=True)
    return repo


def cluster(ids):
    return {"id": "c1", "target": "demo", "learning_ids": ids, "root_cause": "rc", "fix": "fx"}


def test_stages_two_requirements_one_file_draft_in_sequence(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    seen = {}

    def fake_call(prompt, model, stdin=None):
        lid = "L1" if "id: L1" in prompt else "L2"
        seen[lid] = "\nONE\n" in prompt
        return edit("line one", "ONE") if lid == "L1" else edit("ONE", "ONE!")

    monkeypatch.setattr(hr, "call_claude", fake_call)
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(doc_path)])
    monkeypatch.setattr(hr, "validate", lambda row: {"id": row["id"], "verdict": "valid", "file_path": str(doc_path)})
    rows = {"L1": ROW, "L2": dict(ROW, id="L2")}
    entry, vs = run_stages(hr, cluster(["L1", "L2"]), rows, repo)
    assert seen == {"L1": False, "L2": True}  # the second draft saw the first edit
    assert {verdict["learning_id"]: (verdict["verdict"], verdict["reason"]) for verdict in vs} == {"L1": ("applied", "ok"), "L2": ("applied", "ok")}
    assert entry["files"] == {str(doc_path.resolve()): "# a.md\nONE!\nline two\n"}
    assert entry["status"] == "proposed" and entry["applied_ids"] == ["L1", "L2"]


def test_stages_two_files_draft_in_parallel(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, ("a.md", "b.md"))
    paths = {"L1": repo / "a.md", "L2": repo / "b.md"}
    monkeypatch.setattr(hr, "CLAUDE_WORKERS", 4)
    gate = threading.Barrier(2, timeout=5)  # both drafts must be in flight at once, or the barrier times out

    def fake_call(prompt, model, stdin=None):
        gate.wait()
        return edit("line two", "line two\nadded")

    monkeypatch.setattr(hr, "call_claude", fake_call)
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(path) for path in paths.values()])
    monkeypatch.setattr(hr, "validate", lambda row: {"id": row["id"], "verdict": "valid", "file_path": str(paths[row["id"]])})
    rows = {"L1": ROW, "L2": dict(ROW, id="L2")}
    entry, vs = run_stages(hr, cluster(["L1", "L2"]), rows, repo)
    assert [verdict["verdict"] for verdict in vs] == ["applied", "applied"]
    assert all("added" in entry["files"][str(path.resolve())] for path in paths.values())


def test_stages_map_each_outcome_to_a_verdict(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    answers = {
        "L1": edit("line two", "line two\nadded"),
        "L2": json.dumps({"outcome": "already_present", "quote": "line one"}),
        "L3": json.dumps({"outcome": "cannot_do", "reason": "needs_human_decision"}),
        "L4": json.dumps({"outcome": "already_present", "quote": "made up"}),
        "L5": "not json",
    }
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(doc_path)])
    monkeypatch.setattr(hr, "validate", lambda row: {"id": row["id"], "verdict": "valid", "file_path": str(doc_path)})
    monkeypatch.setattr(hr, "draft", lambda row, res, content=None, feedback=None: answers[row["id"]])
    rows = {answer: dict(ROW, id=answer) for answer in answers}
    entry, vs = run_stages(hr, cluster(list(answers)), rows, repo)
    got = {verdict["learning_id"]: (verdict["verdict"], verdict["reason"]) for verdict in vs}
    assert got["L1"] == ("applied", "ok")
    assert got["L2"] == ("stale", "already_present")
    assert next(verdict for verdict in vs if verdict["learning_id"] == "L2")["quote"] == "line one"
    assert got["L3"] == ("draft-failed", "cannot_do: needs_human_decision")
    assert got["L4"][0] == "draft-failed" and "quote not confirmed" in got["L4"][1]
    assert got["L5"][0] == "draft-failed" and "bad_drafter_output" in got["L5"][1]
    assert entry["applied_ids"] == ["L1"]
    assert entry["files"] == {str(doc_path.resolve()): "# a.md\nline one\nline two\nadded\n"}


def test_drafter_prompt_file_lists_closed_set_and_cannot_do_codes():
    prompt = rd.build_prompt(ROW, None, {"verdict": "valid"}, "f.md", "body", None)
    assert all(outcome in prompt for outcome in rd.OUTCOMES)
    assert all(reason_code in prompt for reason_code in config.CANNOT_DO_REASONS)
    assert "{" + "cannot_do_codes" + "}" not in prompt


def test_prompt_carries_no_closed_pr_note():
    row = dict(ROW, reason="too broad")
    prompt = rd.build_prompt(row, {"requirement_id": "R1", "text": "t"}, {"verdict": "valid"}, "f.md", "body", None)
    assert "<close_comment>" not in prompt and "too broad" not in prompt and "{close_note}" not in prompt
