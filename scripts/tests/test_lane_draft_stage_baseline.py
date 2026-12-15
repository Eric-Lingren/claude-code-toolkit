"""Characterization of the drafting half (draft, contract drift, edit containment, per-file sequence, the outcome to
verdict mapping), run against validator_stage.py. Nothing is written, so the new file contents are read from the
stage result. test_lane_draft_stage.py holds the same expectations as direct unit tests.

Covers contract_drift / changed_lines / edit_as_diff directly, the drift rule on a one-learning batch, and
containment of the repo and of the candidate set separately."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from lane_stage_run import run_stages

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def load(name):
    spec = importlib.util.spec_from_file_location(name + "_draft_baseline", lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hr = load("validator_stage")

ROW = {"id": "L1", "improves": "demo", "improves_type": "skill", "problem": "p", "lesson": "l", "fix": "f",
       "requirements": [{"requirement_id": "R1", "text": "t", "source_quote": "q"}]}


def edit(old, new):
    return json.dumps({"outcome": "edit", "old_text": old, "new_text": new})


def make_repo(tmp_path, files=None):
    repo = tmp_path / "repo"
    (repo / "contracts").mkdir(parents=True)
    files = files or {"a.md": "# a.md\nline one\nline two\n"}
    for name, text in files.items():
        (repo / name).write_text(text)
    for git_args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
              ["add", "."], ["commit", "-qm", "init"]):
        subprocess.run(["git", *git_args], cwd=repo, check=True)
    return repo


def cluster(ids):
    return {"id": "c1", "target": "demo", "learning_ids": ids, "root_cause": "rc", "fix": "fx"}


# --- edit containment: candidate set and repo ----------------------------------------------------------------------

def test_contained_target_needs_a_candidate_inside_the_repo(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    other_in_repo = repo / "b.md"
    other_in_repo.write_text("x\n")
    outside = tmp_path / "outside.md"
    outside.write_text("x\n")
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(doc_path), str(outside)])
    assert hr.contained_target(ROW, str(doc_path), repo) == doc_path.resolve()
    assert hr.contained_target(ROW, str(other_in_repo), repo) is None      # inside the repo, not a candidate
    assert hr.contained_target(ROW, str(outside), repo) is None            # a candidate, but outside the repo
    assert hr.contained_target(ROW, "~/evil.md", repo) is None             # neither
    assert hr.contained_target(ROW, str(repo / "sub" / ".." / "a.md"), repo) == doc_path.resolve()
    for empty in (None, "", 7):
        assert hr.contained_target(ROW, empty, repo) is None


def test_stages_rejects_a_path_outside_candidates_and_repo_without_drafting(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    outside = tmp_path / "outside.md"
    outside.write_text("# O\nline one\n")
    calls = []
    monkeypatch.setattr(hr, "call_claude", lambda *a_, **kwargs: calls.append(1) or edit("line one", "X"))
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(doc_path), str(outside)])
    paths = {"L1": str(outside), "L2": str(repo / "contracts" / "c.md"), "L3": str(doc_path)}
    monkeypatch.setattr(hr, "validate", lambda row: {"id": row["id"], "verdict": "valid", "file_path": paths[row["id"]]})
    rows = {path: dict(ROW, id=path) for path in paths}
    _, vs_ = run_stages(hr, cluster(list(paths)), rows, repo)
    got = {verdict["learning_id"]: (verdict["verdict"], verdict["reason"]) for verdict in vs_}
    assert got["L1"] == ("draft-failed", "file_path_outside_worktree_or_candidates")
    assert got["L2"] == ("draft-failed", "file_path_outside_worktree_or_candidates")
    assert got["L3"] == ("applied", "ok")
    assert len(calls) == 1 and outside.read_text() == "# O\nline one\n"


# --- drafting: exact old_text, 1 retry, prompt ---------------------------------------------------------------------

def test_draft_builds_the_prompt_for_the_requirement_and_the_given_content(tmp_path, monkeypatch):
    doc_path = tmp_path / "f.md"
    doc_path.write_text("on disk\n")
    seen = []
    monkeypatch.setattr(hr, "call_claude", lambda prompt, model, stdin=None: seen.append((prompt, model)) or "ans")
    verdict = {"verdict": "valid", "file_path": str(doc_path), "requirement_id": "R1"}
    assert hr.draft(ROW, verdict) == "ans"
    assert "on disk" in seen[0][0] and "R1" in seen[0][0] and seen[0][1] == hr.config.DRAFTER_MODEL
    hr.draft(ROW, verdict, "edited so far\n", "old text has 0 matches")
    assert "edited so far" in seen[1][0] and "on disk" not in seen[1][0] and "old text has 0 matches" in seen[1][0]


def test_stages_retries_a_bad_match_once_with_the_script_error(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    prompts = []

    def fake_call(prompt, model, stdin=None):
        prompts.append(prompt)
        return edit("nowhere", "x") if len(prompts) == 1 else edit("line two", "line two\nadded")

    monkeypatch.setattr(hr, "call_claude", fake_call)
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(doc_path)])
    monkeypatch.setattr(hr, "validate", lambda row: {"id": row["id"], "verdict": "valid", "file_path": str(doc_path)})
    entry, vs_ = run_stages(hr, cluster(["L1"]), {"L1": ROW}, repo)
    assert len(prompts) == 2 and "Your previous answer was rejected" in prompts[1] and "expected exactly 1" in prompts[1]
    assert [(verdict["verdict"], verdict["reason"]) for verdict in vs_] == [("applied", "ok")]
    assert entry["files"][str(doc_path.resolve())].endswith("line two\nadded\n")


@pytest.mark.parametrize("old", ["nowhere", "line"])
def test_stages_second_bad_match_is_draft_failed_and_nothing_is_written(tmp_path, monkeypatch, old):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    calls = []
    monkeypatch.setattr(hr, "call_claude", lambda *a_, **kwargs: calls.append(1) or edit(old, "x"))
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(doc_path)])
    monkeypatch.setattr(hr, "validate", lambda row: {"id": row["id"], "verdict": "valid", "file_path": str(doc_path)})
    entry, vs_ = run_stages(hr, cluster(["L1"]), {"L1": ROW}, repo)
    assert len(calls) == 2 and entry["status"] == "no-change"
    assert vs_[0]["verdict"] == "draft-failed" and "old_text_no_unique_match" in vs_[0]["reason"]
    assert doc_path.read_text() == "# a.md\nline one\nline two\n"


# --- contract drift -------------------------------------------------------------------------------------------------

def test_changed_lines_keeps_only_added_and_removed_lines():
    diff = "--- a\n+++ b\n context\n-old\n+new\n"
    assert hr.changed_lines(diff) == ["-old", "+new"]


def test_edit_as_diff_marks_old_lines_minus_and_new_lines_plus():
    assert hr.edit_as_diff({"old_text": "a\nb", "new_text": "c"}) == "-a\n-b\n+c"


@pytest.fixture
def contracts(tmp_path):
    contracts_dir = tmp_path / "contracts"
    contracts_dir.mkdir()
    (contracts_dir / "one.md").write_text("`widget`\n")
    (contracts_dir / "one.json").write_text('{"widget": {"type": "string"}}\n')
    (contracts_dir / "two.md").write_text("`gadget`\n")
    (contracts_dir / "two-schema.json").write_text('{"gadget": {"type": "string"}}\n')
    (contracts_dir / "three.md").write_text("`thing`\n")
    (contracts_dir / "four.md").write_text("`thing`\n")
    (contracts_dir / "four.json").write_text('{"other": {}}\n')
    (tmp_path / "plain.md").write_text("x\n")
    return contracts_dir


def test_contract_drift_fires_on_a_schema_field_in_json_or_dash_schema_json(contracts):
    assert hr.contract_drift(str(contracts / "one.md"), "-`widget` is a string\n+`widget` is a number")
    assert hr.contract_drift(str(contracts / "two.md"), "+`gadget` is a number")
    assert hr.contract_drift(str(contracts / "one.md"), "+`a.b` and `widget`")


def test_contract_drift_ignores_what_is_not_a_schema_field_edit(contracts, tmp_path):
    assert not hr.contract_drift(str(contracts / "one.md"), "+plain prose, no backticks")
    assert not hr.contract_drift(str(contracts / "one.md"), " `widget` is only context")
    assert not hr.contract_drift(str(contracts / "one.md"), "+`unknown` field")
    assert not hr.contract_drift(str(contracts / "three.md"), "+`thing`")           # no schema counterpart
    assert not hr.contract_drift(str(contracts / "four.md"), "+`thing`")            # schema does not define it
    assert not hr.contract_drift(str(contracts / "one.json"), "+`widget`")          # not a .md file
    assert not hr.contract_drift(str(tmp_path / "plain.md"), "+`widget`")           # not in a contracts dir


def test_contract_drift_sends_the_whole_batch_to_needs_human_review(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"a.md": "# a\nline one\nline two\n", "contracts/c.md": "# C\n`widget` is a string\n",
                                "contracts/c.json": '{"widget": {"type": "string"}}\n'})
    doc_path, contract_path = repo / "a.md", repo / "contracts" / "c.md"
    answers = {"L1": edit("line two", "line two\nadded"), "L2": edit("`widget` is a string", "`widget` is a number"),
               "L3": json.dumps({"outcome": "already_present", "quote": "line one"})}
    paths = {"L1": doc_path, "L2": contract_path, "L3": doc_path}
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(doc_path), str(contract_path)])
    monkeypatch.setattr(hr, "validate", lambda row: {"id": row["id"], "verdict": "valid", "file_path": str(paths[row["id"]])})
    monkeypatch.setattr(hr, "draft", lambda row, res, content=None, feedback=None: answers[row["id"]])
    rows = {answer: dict(ROW, id=answer) for answer in answers}
    entry, vs_ = run_stages(hr, cluster(list(answers)), rows, repo)
    assert entry["status"] == "needs-human-review" and entry["reasons"] == ["contract-drift"]
    # every drafted edit goes, the one that is already present does not
    assert {verdict["learning_id"]: (verdict["verdict"], verdict["reason"]) for verdict in vs_} == {
        "L1": ("needs-human-review", "contract-drift"), "L2": ("needs-human-review", "contract-drift")}
    assert doc_path.read_text() == "# a\nline one\nline two\n" and contract_path.read_text() == "# C\n`widget` is a string\n"
    assert subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout == ""


def test_a_contract_edit_that_touches_no_schema_field_does_not_drift(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"contracts/c.md": "# C\nprose here\n", "contracts/c.json": '{"widget": {}}\n'})
    contract_path = repo / "contracts" / "c.md"
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(contract_path)])
    monkeypatch.setattr(hr, "validate", lambda row: {"id": row["id"], "verdict": "valid", "file_path": str(contract_path)})
    monkeypatch.setattr(hr, "draft", lambda row, res, content=None, feedback=None: edit("prose here", "other prose"))
    entry, vs_ = run_stages(hr, cluster(["L1"]), {"L1": ROW}, repo)
    assert [verdict["verdict"] for verdict in vs_] == ["applied"] and "other prose" in entry["files"][str(contract_path.resolve())]
