"""Characterization of the interactive flow in improve-skill-learnings/SKILL.md, and its move onto the lane pipeline.

The picker, run-all, per-diff y/n and one-commit-per-approval flow are unchanged. Validation and drafting are no longer
inline prompts: the skill runs interactive_run.py, which uses the ported core (validator_stage) and the same prompt files as
the headless lane. There is no gate: no replay, no blind verifier, no scope redraft, no all-or-nothing drop.
"""
import json
import subprocess
from pathlib import Path

import importlib.util

SKILL = Path(__file__).resolve().parent.parent.parent / "skills" / "improve-skill-learnings" / "SKILL.md"
TEXT = SKILL.read_text()


def section(start, end):
    start_index = TEXT.index(start)
    return TEXT[start_index:TEXT.index(end, start_index)]


def test_target_picker_and_run_all_offer():
    section_text = section("## Step 2:", "## Step 3:")
    assert "Ask the user which target" in section_text
    assert "Run all (N learnings)" in section_text
    assert "TOTAL ≤ 10" in section_text
    assert "at most 4 options" in section_text


def test_pick_one_loop_and_target_run_all():
    section_text = section("## Step 5:", "## Step 6:")
    assert "Pick a learning to apply (number), or \"done\" to stop:" in section_text
    assert "Run all <N> for <target>" in section_text
    assert "Each diff still gets its own y/n." in section_text


def test_per_diff_apply_prompt_still_present():
    section_text = section("## Step 6:", "## Step 7:")
    assert "Apply? [y/n]" in section_text
    assert "Wait for response." in section_text
    assert "Print \"Skipped.\"" in section_text


def test_contract_drift_ask_present():
    section_text = section("## Step 6:", "## Step 7:")
    assert "type drift" in section_text
    assert "Ask whether to extend the change to those files." in section_text


def test_interactive_marks_learnings_via_update_learning():
    s7 = section("## Step 7:", "## Step 8:")
    assert "update-learning.py" in s7 and "`applied`" in s7
    for word in ("stale", "invalid", "retarget", "needs-human-review"):
        assert word in s7
    code = (Path(__file__).resolve().parent.parent / "learnings-lane" / "interactive_run.py").read_text()
    assert '"--status"' in code and '"--improves-type"' in code and "update-learning.py" in code


def test_drafting_stays_in_the_script_not_inline():
    assert "Drafting a diff\ninline in your own turn is a process violation" in TEXT
    assert "Spawn ONE Haiku validation agent" not in TEXT


def test_one_commit_per_learning_in_interactive_mode():
    section_text = section("## Step 7:", "## Step 8:")
    assert "one commit" in section_text and "`Learning-Ids`" in section_text and "Requirement-Ids" not in section_text
    assert "Auto-loop" in section_text


# --- the interactive flow runs the lane pipeline ------------------------------------------------------------

LANE = Path(__file__).resolve().parent.parent / "learnings-lane"


def test_skill_calls_the_shared_pipeline_script():
    assert "learnings-lane/interactive_run.py" in TEXT
    s6 = section("## Step 6:", "## Step 7:")
    assert "interactive_run.py \\\n  propose <target>" in s6
    for mod in ("requirement_split", "validator_stage", "requirement_drafter"):
        assert mod in s6
    assert "interactive_run.py \\\n  apply" in section("## Step 7:", "## Step 8:")


def test_skill_has_no_duplicated_validator_or_drafter_prompt_text():
    assert "validator_prompt.md" in TEXT and "drafter_prompt.md" in TEXT
    for name in ("validator_prompt.md", "drafter_prompt.md"):
        lines = [line.strip() for line in (LANE / name).read_text().splitlines() if len(line.strip()) > 40]
        assert lines
        assert [line for line in lines if line in TEXT] == [], name
    assert "You are a learning validation agent" not in TEXT
    assert "You are drafting" not in TEXT


def test_no_ask_user_question_for_end_of_session_suggestions():
    tail = TEXT[TEXT.index("## Step 8:"):]
    assert "Never use AskUserQuestion" in tail
    assert "AskUserQuestion" not in tail.replace("Never use AskUserQuestion for it.", "")


def test_prompts_not_inlined_in_the_ported_core_either():
    code = (LANE / "validator_stage.py").read_text()
    assert "prompt_from_skill" not in code and "SKILL.md" not in code.split("def ")[0].split("# What")[-1]


def load_ir():
    spec = importlib.util.spec_from_file_location("interactive_run", LANE / "interactive_run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture(tmp_path, monkeypatch):
    ir = load_ir()
    repo = tmp_path / "repo"
    repo.mkdir()
    doc_path = repo / "a.md"
    doc_path.write_text("# A\nline one\nline two\n")
    for git_args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
              ["add", "."], ["commit", "-qm", "init"]):
        subprocess.run(["git", *git_args], cwd=repo, check=True)
    rows = [{"schema_version": "2", "id": learning_id, "timestamp": "2026-01-01T00:00:00Z", "type": "self", "reported_by": "t",
             "improves": "demo", "improves_type": "skill", "cause": "general_best_practice", "cause_label": None,
             "problem": f"p{learning_id}", "why_missed": "w", "lesson": f"l{learning_id}", "fix": f"fix {learning_id}",
             "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}], "confidence": "confirmed",
             "status": "captured"} for learning_id in ("L1", "L2")]
    jl = tmp_path / "unified-learnings.jsonl"
    jl.write_text("".join(json.dumps(learning_row) + "\n" for learning_row in rows))
    hr = ir.validator_stage
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(doc_path)])
    monkeypatch.setattr(hr, "validate", lambda row: {"id": row["id"], "verdict": "valid", "reason": "ok",
                                                      "file_path": str(doc_path)})
    anchors = {"L1": "line two", "L2": "line one"}
    monkeypatch.setattr(hr, "draft", lambda row, verdict, content=None, feedback=None: json.dumps(
        {"outcome": "edit", "old_text": anchors[row["id"]], "new_text": anchors[row["id"]] + f"\nadded line for {row['id']}"}))
    return ir, repo, doc_path, jl


def splitter(req):
    return {"requirements": [{"requirement_id": "R1", "text": req["source"], "source_quote": req["source"]}]}


def checker(req):
    return {"ok": True, "lumped": [], "no_concrete_ask": False, "reason": "ok"}


def head(repo):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def test_propose_writes_nothing_before_approval(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = fixture(tmp_path, monkeypatch)
    rows_before, file_before, sha = jl.read_bytes(), doc_path.read_text(), head(repo)
    proposal = ir.propose("demo", None, jl, repo, splitter, checker)
    assert jl.read_bytes() == rows_before
    assert doc_path.read_text() == file_before and head(repo) == sha
    assert subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout == ""
    assert proposal["learning_ids"] == ["L1", "L2"]
    assert sorted((applied_entry["learning_id"], applied_entry["requirement_id"]) for applied_entry in proposal["applied"]) == [("L1", "R1"), ("L2", "R1")]
    assert {update["learning_id"]: update["status"] for update in proposal["updates"]} == {"L1": "applied", "L2": "applied"}
    shown = ir.render(proposal)
    assert "L1:R1" in shown and "+added line for L1" in shown and "Apply? [y/n]" in shown
    assert jl.read_bytes() == rows_before and doc_path.read_text() == file_before


def test_declined_proposal_leaves_rows_and_files_untouched(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = fixture(tmp_path, monkeypatch)
    rows_before, file_before = jl.read_bytes(), doc_path.read_text()
    ir.render(ir.propose("demo", ["L1"], jl, repo, splitter, checker))
    assert jl.read_bytes() == rows_before and doc_path.read_text() == file_before


def test_apply_after_approval_commits_with_one_learning_ids_trailer_then_marks_rows(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = fixture(tmp_path, monkeypatch)
    proposal = ir.propose("demo", None, jl, repo, splitter, checker)
    sha = ir.apply(proposal, ir.make_updater(jl))
    assert sha == head(repo)
    assert "added line for L1" in doc_path.read_text() and "added line for L2" in doc_path.read_text()
    msg = subprocess.run(["git", "log", "--format=%B", "-1"], cwd=repo, capture_output=True, text=True).stdout
    assert [line for line in msg.splitlines() if line.startswith("Learning-Ids")] == ["Learning-Ids: L1,L2"]
    assert "Requirement-Ids" not in msg
    rows = {json.loads(line)["id"]: json.loads(line) for line in jl.read_text().splitlines()}
    assert rows["L1"]["status"] == "applied" and rows["L2"]["status"] == "applied"
    assert rows["L1"]["requirements"][0]["requirement_id"] == "R1"


def test_apply_refuses_when_target_changed_since_proposal(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = fixture(tmp_path, monkeypatch)
    proposal = ir.propose("demo", ["L1"], jl, repo, splitter, checker)
    doc_path.write_text(doc_path.read_text() + "drift\n")
    rows_before = jl.read_bytes()
    try:
        ir.apply(proposal, ir.make_updater(jl))
        assert False, "expected refusal"
    except RuntimeError as error:
        assert "changed since" in str(error)
    assert jl.read_bytes() == rows_before


def test_stale_verdict_is_held_until_apply(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(ir.validator_stage, "validate", lambda row: {
        "id": row["id"], "verdict": "no_longer_relevant", "reason": "gone", "file_path": str(doc_path)})
    rows_before = jl.read_bytes()
    proposal = ir.propose("demo", ["L1"], jl, repo, splitter, checker)
    assert jl.read_bytes() == rows_before
    assert proposal["files"] == {} and proposal["updates"] == [{"learning_id": "L1", "status": "stale"}]
    assert ir.apply(proposal, ir.make_updater(jl)) is None
    rows = {json.loads(line)["id"]: json.loads(line) for line in jl.read_text().splitlines()}
    assert rows["L1"]["status"] == "stale" and rows["L2"]["status"] == "captured"


def test_cli_has_no_flags():
    code = (LANE / "interactive_run.py").read_text()
    assert "argparse" not in code and '"--' not in code.split("def make_updater")[0]


# --- no gate: requirements, partial drafts and replay -----------------------------------------------------------

def test_learning_with_only_some_requirements_drafted_is_still_proposed(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = fixture(tmp_path, monkeypatch)
    reqs = [{"requirement_id": "R1", "text": "add one", "source_quote": "fix L1"},
            {"requirement_id": "R2", "text": "add two", "source_quote": "fix L1"}]
    rows = [json.loads(line) for line in jl.read_text().splitlines()]
    rows[0].update(requirements=reqs, requirements_source="fix", schema_version="3")
    jl.write_text("".join(json.dumps(learning_row) + "\n" for learning_row in rows))
    core = ir.validator_stage
    monkeypatch.setattr(core, "validate", lambda row: {"id": row["id"], "verdicts": [
        {"requirement_id": rid, "verdict": "valid", "reason": "ok", "file_path": str(doc_path)} for rid in ("R1", "R2")]})

    def draft(row, verdict, content=None, feedback=None):
        if verdict.get("requirement_id") == "R2":
            return json.dumps({"outcome": "cannot_do", "reason_code": "needs_other_file", "reason": "elsewhere"})
        return json.dumps({"outcome": "edit", "old_text": "line two", "new_text": "line two\nadded line for L1"})
    monkeypatch.setattr(core, "draft", draft)
    proposal = ir.propose("demo", ["L1"], jl, repo, splitter, checker)
    assert [(applied_entry["learning_id"], applied_entry["requirement_id"]) for applied_entry in proposal["applied"]] == [("L1", "R1")]
    assert any(verdict_entry["requirement_id"] == "R2" and verdict_entry["verdict"] == "draft-failed" for verdict_entry in proposal["verdicts"])
    assert "added line for L1" in proposal["files"][str(doc_path.resolve())]
    assert proposal["updates"] == [{"learning_id": "L1", "status": "applied", "applied_quote": "added line for L1"}]
    assert proposal["trailers"] == ["Learning-Ids: L1"]
    shown = ir.render(proposal)
    assert "L1:R1" in shown and "+added line for L1" in shown and "L1  draft-failed" in shown
    sha = ir.apply(proposal, ir.make_updater(jl))
    assert sha == head(repo) and "added line for L1" in doc_path.read_text()


def test_commit_message_has_one_learning_ids_line_and_no_requirement_ids(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = fixture(tmp_path, monkeypatch)
    proposal = ir.propose("demo", None, jl, repo, splitter, checker)
    assert proposal["trailers"] == ["Learning-Ids: L1,L2"]
    ir.apply(proposal, ir.make_updater(jl))
    msg = subprocess.run(["git", "log", "--format=%B", "-1"], cwd=repo, capture_output=True, text=True).stdout
    assert len([line for line in msg.splitlines() if line.startswith("Learning-Ids:")]) == 1
    assert "Requirement-Ids" not in msg


def test_commit_trailers_lists_the_given_learning_ids():
    ir = load_ir()
    assert ir.commit_trailers(["L1", "L2"]) == ["Learning-Ids: L1,L2"]
    assert ir.commit_trailers(["L9"]) == ["Learning-Ids: L9"]


def test_interactive_run_imports_nothing_from_the_gate_or_the_old_driver():
    import ast
    tree = ast.parse((LANE / "interactive_run.py").read_text())
    named = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    named |= {name.name for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom)) for name in node.names}
    for gone in ("headless_run", "cluster_target", "lane_select", "requirement_ledger", "replay_review", "gate_runner",
                 "requirement_verifier", "ledger_checks"):
        assert gone not in named, gone
    code = (LANE / "interactive_run.py").read_text()
    assert "require_ledger" not in code and "LedgerError" not in code
    assert "verify_fn" not in code and "dry_run" not in code


def test_no_test_file_loads_the_old_driver():
    import re
    old = "headless" + "_run"
    pat = re.compile(rf'load\("{old}"\)|spec_from_file_location\("{old}"|\.{old}\b|import {old}|from {old}')
    for test_file in Path(__file__).resolve().parent.glob("test_*.py"):
        assert not pat.search(test_file.read_text()), test_file.name
