"""validator_stage.py drafting half: the drafter stage, edit containment and the contract drift check.

Unit tests for draft_stage; test_lane_draft_stage_baseline.py pins the same behavior as characterization tests.
Nothing here touches requirement tracking or git: draft_stage returns verdicts and new file contents and writes
nothing."""
import importlib.util
import json
import subprocess
import threading
from pathlib import Path

import pytest

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("validator_stage_draft_under_test", lane_dir / "validator_stage.py")
vs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vs)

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


def ready_for(rows_and_paths):
    """[(row, res)] the way map_verdicts hands them over."""
    return [(row, {"verdict": "valid", "file_path": str(path)}) for row, path in rows_and_paths]


def row(learning_id):
    return dict(ROW, id=learning_id)


# --- independence ---------------------------------------------------------------------------------------------------

def code_text():
    return "\n".join(line for line in (lane_dir / "validator_stage.py").read_text().splitlines() if not line.lstrip().startswith("#"))


def test_ported_code_has_no_reference_to_the_removed_pieces():
    text = code_text()
    for gone in ("ledger", "Requirement-Ids", "parse_hunks", "apply_diff", "gate_runner", "headless_run", "all-or-nothing"):
        assert gone not in text
    assert "ledger" not in text.lower()


def test_header_comment_has_no_reference_to_the_removed_pieces_either():
    text = (lane_dir / "validator_stage.py").read_text()
    for gone in ("ledger", "Requirement-Ids", "parse_hunks", "apply_diff"):
        assert gone not in text


def test_draft_stage_writes_nothing_and_never_commits(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    monkeypatch.setattr(vs, "call_claude", lambda *a_, **kwargs: edit("line two", "line two\nadded"))
    verdicts, contents, drifted = vs.draft_stage(ready_for([(row("L1"), doc_path)]))
    assert contents == {str(doc_path): "# a.md\nline one\nline two\nadded\n"} and not drifted
    assert doc_path.read_text() == "# a.md\nline one\nline two\n"
    assert subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout == ""
    assert 'git(' not in code_text() and '"commit"' not in code_text() and "write_text(contents" not in code_text()


# --- edit containment: candidate set and repo -----------------------------------------------------------------------

def test_contained_target_needs_a_candidate_inside_the_repo(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    other_in_repo = repo / "b.md"
    other_in_repo.write_text("x\n")
    outside = tmp_path / "outside.md"
    outside.write_text("x\n")
    monkeypatch.setattr(vs, "type_paths", lambda slug, learning_type: [str(doc_path), str(outside)])
    assert vs.contained_target(ROW, str(doc_path), repo) == doc_path.resolve()
    assert vs.contained_target(ROW, str(other_in_repo), repo) is None
    assert vs.contained_target(ROW, str(outside), repo) is None
    assert vs.contained_target(ROW, "~/evil.md", repo) is None
    assert vs.contained_target(ROW, str(repo / "sub" / ".." / "a.md"), repo) == doc_path.resolve()
    for empty in (None, "", 7):
        assert vs.contained_target(ROW, empty, repo) is None


def test_a_path_outside_candidates_and_repo_never_reaches_the_drafter(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    outside = tmp_path / "outside.md"
    outside.write_text("# O\nline one\n")
    calls = []
    monkeypatch.setattr(vs, "call_claude", lambda *a_, **kwargs: calls.append(1) or edit("line one", "X"))
    monkeypatch.setattr(vs, "type_paths", lambda slug, learning_type: [str(doc_path), str(outside)])
    paths = {"L1": outside, "L2": repo / "contracts" / "c.md", "L3": doc_path}
    verdicts, ready = [], []
    for lid, path in paths.items():
        vv, rr = vs.map_verdicts(row(lid), {"id": lid, "verdict": "valid", "file_path": str(path)}, repo)
        verdicts += vv
        ready += rr
    assert {verdict["learning_id"]: (verdict["verdict"], verdict["reason"]) for verdict in verdicts} == {
        "L1": ("draft-failed", "file_path_outside_worktree_or_candidates"),
        "L2": ("draft-failed", "file_path_outside_worktree_or_candidates")}
    dv, contents, _ = vs.draft_stage(ready)
    assert [(verdict["learning_id"], verdict["verdict"]) for verdict in dv] == [("L3", "applied")]
    assert len(calls) == 1 and outside.read_text() == "# O\nline one\n"


# --- drafting: prompt, exact old_text, 1 retry ----------------------------------------------------------------------

def test_draft_builds_the_prompt_for_the_requirement_and_the_given_content(tmp_path, monkeypatch):
    doc_path = tmp_path / "f.md"
    doc_path.write_text("on disk\n")
    seen = []
    monkeypatch.setattr(vs, "call_claude", lambda prompt, model, stdin=None: seen.append((prompt, model)) or "ans")
    verdict = {"verdict": "valid", "file_path": str(doc_path), "requirement_id": "R1"}
    assert vs.draft(ROW, verdict) == "ans"
    assert "on disk" in seen[0][0] and "R1" in seen[0][0] and seen[0][1] == vs.config.DRAFTER_MODEL
    vs.draft(ROW, verdict, "edited so far\n", "old text has 0 matches")
    assert "edited so far" in seen[1][0] and "on disk" not in seen[1][0] and "old text has 0 matches" in seen[1][0]


def test_a_bad_match_is_retried_once_with_the_script_error(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    prompts = []

    def fake_call(prompt, model, stdin=None):
        prompts.append(prompt)
        return edit("nowhere", "x") if len(prompts) == 1 else edit("line two", "line two\nadded")

    monkeypatch.setattr(vs, "call_claude", fake_call)
    verdicts, contents, _ = vs.draft_stage(ready_for([(row("L1"), doc_path)]))
    assert len(prompts) == 2 and "Your previous answer was rejected" in prompts[1] and "expected exactly 1" in prompts[1]
    assert [(verdict["verdict"], verdict["reason"]) for verdict in verdicts] == [("applied", "ok")]
    assert contents[str(doc_path)].endswith("line two\nadded\n")


@pytest.mark.parametrize("old", ["nowhere", "line"])  # 0 matches, 2+ matches
def test_a_second_bad_match_is_draft_failed_and_the_file_is_left_alone(tmp_path, monkeypatch, old):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    calls = []
    monkeypatch.setattr(vs, "call_claude", lambda *a_, **kwargs: calls.append(1) or edit(old, "x"))
    verdicts, contents, drifted = vs.draft_stage(ready_for([(row("L1"), doc_path)]))
    assert len(calls) == 2 and contents == {} and not drifted
    assert verdicts[0]["verdict"] == "draft-failed" and "old_text_no_unique_match" in verdicts[0]["reason"]
    assert doc_path.read_text() == "# a.md\nline one\nline two\n"


def test_each_outcome_maps_to_a_verdict(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    answers = {
        "L1": edit("line two", "line two\nadded"),
        "L2": json.dumps({"outcome": "already_present", "quote": "line one"}),
        "L3": json.dumps({"outcome": "cannot_do", "reason": "needs_human_decision"}),
        "L4": json.dumps({"outcome": "already_present", "quote": "made up"}),
        "L5": "not json",
    }
    monkeypatch.setattr(vs, "draft", lambda learning_row, res, content=None, feedback=None: answers[learning_row["id"]])
    verdicts, contents, _ = vs.draft_stage(ready_for([(row(answer), doc_path) for answer in answers]))
    got = {verdict["learning_id"]: (verdict["verdict"], verdict["reason"]) for verdict in verdicts}
    assert got["L1"] == ("applied", "ok")
    assert got["L2"] == ("stale", "already_present")
    assert next(verdict for verdict in verdicts if verdict["learning_id"] == "L2")["quote"] == "line one"
    assert got["L3"] == ("draft-failed", "cannot_do: needs_human_decision")
    assert got["L4"][0] == "draft-failed" and "quote not confirmed" in got["L4"][1]
    assert got["L5"][0] == "draft-failed" and "bad_drafter_output" in got["L5"][1]
    assert contents == {str(doc_path): "# a.md\nline one\nline two\nadded\n"}


def test_verdicts_carry_requirement_id_and_cluster_id_only_when_set(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    monkeypatch.setattr(vs, "draft", lambda learning_row, res, content=None, feedback=None: edit("line two", "line two\nadded"))
    plain, _, _ = vs.draft_stage([(row("L1"), {"verdict": "valid", "file_path": str(doc_path)})])
    assert plain == [{"learning_id": "L1", "verdict": "applied", "reason": "ok", "file_path": str(doc_path)}]
    full, _, _ = vs.draft_stage([(row("L1"), {"verdict": "valid", "file_path": str(doc_path), "requirement_id": "R1"})], cluster_id="c1")
    assert full == [{"learning_id": "L1", "cluster_id": "c1", "verdict": "applied", "reason": "ok",
                     "file_path": str(doc_path), "requirement_id": "R1"}]


# --- sequence per file, parallel across files -----------------------------------------------------------------------

def test_two_requirements_of_one_file_draft_in_sequence(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    doc_path = repo / "a.md"
    seen = {}

    def fake_call(prompt, model, stdin=None):
        lid = "L1" if "id: L1" in prompt else "L2"
        seen[lid] = "\nONE\n" in prompt
        return edit("line one", "ONE") if lid == "L1" else edit("ONE", "ONE!")

    monkeypatch.setattr(vs, "call_claude", fake_call)
    verdicts, contents, _ = vs.draft_stage(ready_for([(row("L1"), doc_path), (row("L2"), doc_path)]))
    assert seen == {"L1": False, "L2": True}
    assert [(verdict["learning_id"], verdict["verdict"]) for verdict in verdicts] == [("L1", "applied"), ("L2", "applied")]
    assert contents == {str(doc_path): "# a.md\nONE!\nline two\n"}


def test_two_files_draft_in_parallel(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"a.md": "# a.md\nline one\nline two\n", "b.md": "# b.md\nline one\nline two\n"})
    paths = {"L1": repo / "a.md", "L2": repo / "b.md"}
    monkeypatch.setattr(vs, "CLAUDE_WORKERS", 4)
    gate = threading.Barrier(2, timeout=5)  # both drafts must be in flight at once, or the barrier times out

    def fake_call(prompt, model, stdin=None):
        gate.wait()
        return edit("line two", "line two\nadded")

    monkeypatch.setattr(vs, "call_claude", fake_call)
    verdicts, contents, _ = vs.draft_stage(ready_for([(row(learning_id), path) for learning_id, path in paths.items()]))
    assert [verdict["verdict"] for verdict in verdicts] == ["applied", "applied"]
    assert set(contents) == {str(path) for path in paths.values()} and all("added" in text for text in contents.values())


def test_pmap_preserves_order_and_propagates_errors():
    assert vs.pmap(lambda value: value * 2, [1, 2, 3, 4, 5]) == [2, 4, 6, 8, 10]

    def boom(value):
        if value == 3:
            raise vs.ClaudeCallError("x")
        return value
    with pytest.raises(vs.ClaudeCallError):
        vs.pmap(boom, [1, 2, 3, 4])


def test_a_failed_drafter_call_raises_instead_of_becoming_a_verdict(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)

    def boom(*a_, **kwargs):
        raise vs.ClaudeCallError("claude -p exited 3")

    monkeypatch.setattr(vs, "call_claude", boom)
    with pytest.raises(vs.ClaudeCallError, match="exited 3"):
        vs.draft_stage(ready_for([(row("L1"), repo / "a.md")]))


# --- contract drift -------------------------------------------------------------------------------------------------

def test_changed_lines_keeps_only_added_and_removed_lines():
    assert vs.changed_lines("--- a\n+++ b\n context\n-old\n+new\n") == ["-old", "+new"]


def test_edit_as_diff_marks_old_lines_minus_and_new_lines_plus():
    assert vs.edit_as_diff({"old_text": "a\nb", "new_text": "c"}) == "-a\n-b\n+c"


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
    assert vs.contract_drift(str(contracts / "one.md"), "-`widget` is a string\n+`widget` is a number")
    assert vs.contract_drift(str(contracts / "two.md"), "+`gadget` is a number")
    assert vs.contract_drift(str(contracts / "one.md"), "+`a.b` and `widget`")


def test_contract_drift_ignores_what_is_not_a_schema_field_edit(contracts, tmp_path):
    assert not vs.contract_drift(str(contracts / "one.md"), "+plain prose, no backticks")
    assert not vs.contract_drift(str(contracts / "one.md"), " `widget` is only context")
    assert not vs.contract_drift(str(contracts / "one.md"), "+`unknown` field")
    assert not vs.contract_drift(str(contracts / "three.md"), "+`thing`")
    assert not vs.contract_drift(str(contracts / "four.md"), "+`thing`")
    assert not vs.contract_drift(str(contracts / "one.json"), "+`widget`")
    assert not vs.contract_drift(str(tmp_path / "plain.md"), "+`widget`")


def test_contract_drift_sends_the_whole_batch_to_needs_human_review(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"a.md": "# a\nline one\nline two\n", "contracts/c.md": "# C\n`widget` is a string\n",
                                "contracts/c.json": '{"widget": {"type": "string"}}\n'})
    doc_path, contract_path = repo / "a.md", repo / "contracts" / "c.md"
    answers = {"L1": edit("line two", "line two\nadded"), "L2": edit("`widget` is a string", "`widget` is a number"),
               "L3": json.dumps({"outcome": "already_present", "quote": "line one"})}
    paths = {"L1": doc_path, "L2": contract_path, "L3": doc_path}
    monkeypatch.setattr(vs, "draft", lambda learning_row, res, content=None, feedback=None: answers[learning_row["id"]])
    verdicts, contents, drifted = vs.draft_stage(ready_for([(row(answer), paths[answer]) for answer in answers]), cluster_id="c1")
    assert drifted and contents == {}
    # every drafted edit goes to review, the already-present one is not an edit and is left out
    assert {verdict["learning_id"]: (verdict["verdict"], verdict["reason"]) for verdict in verdicts} == {
        "L1": ("needs-human-review", "contract-drift"), "L2": ("needs-human-review", "contract-drift")}
    assert all(verdict["cluster_id"] == "c1" for verdict in verdicts)
    assert doc_path.read_text() == "# a\nline one\nline two\n" and contract_path.read_text() == "# C\n`widget` is a string\n"
    assert subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout == ""


def test_a_contract_edit_that_touches_no_schema_field_does_not_drift(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, {"contracts/c.md": "# C\nprose here\n", "contracts/c.json": '{"widget": {}}\n'})
    contract_path = repo / "contracts" / "c.md"
    monkeypatch.setattr(vs, "draft", lambda learning_row, res, content=None, feedback=None: edit("prose here", "other prose"))
    verdicts, contents, drifted = vs.draft_stage(ready_for([(row("L1"), contract_path)]))
    assert not drifted and [verdict["verdict"] for verdict in verdicts] == ["applied"] and "other prose" in contents[str(contract_path)]
