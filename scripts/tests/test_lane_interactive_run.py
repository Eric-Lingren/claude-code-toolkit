"""interactive_run.py: the interactive propose / show / apply flow, run over the validator_stage core.

Covers row updates per verdict, what propose holds back, render sections, apply order, and the flag-less CLI over a
stub claude binary."""
import importlib.util
import json
import stat
import subprocess
from pathlib import Path

import pytest
from jsonschema import Draft7Validator

SCHEMA = Path(__file__).resolve().parents[2] / "contracts" / "learning-schema.json"
LANE = Path(__file__).resolve().parent.parent / "learnings-lane"


def load_ir():
    spec = importlib.util.spec_from_file_location("interactive_run_under_test", LANE / "interactive_run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def core_of(ir):
    return ir.validator_stage


def row(learning_id, **kw):
    base = {"schema_version": "2", "id": learning_id, "timestamp": "2026-01-01T00:00:00Z", "type": "self", "reported_by": "t",
            "improves": "demo", "improves_type": "skill", "cause": "general_best_practice", "cause_label": None,
            "problem": f"p{learning_id}", "why_missed": "w", "lesson": f"l{learning_id}", "fix": f"fix {learning_id}",
            "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}], "confidence": "confirmed",
            "status": "captured"}
    return dict(base, **kw)


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def make_repo(tmp_path, text="# A\nline one\nline two\n"):
    repo = tmp_path / "repo"
    repo.mkdir()
    doc_path = repo / "a.md"
    doc_path.write_text(text)
    for git_args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
              ["add", "."], ["commit", "-qm", "init"]):
        git(repo, *git_args)
    return repo, doc_path


def setup(tmp_path, monkeypatch, rows=None, validate=None, drafts=None):
    ir = load_ir()
    repo, doc_path = make_repo(tmp_path)
    rows = rows or [row("L1"), row("L2")]
    jl = tmp_path / "unified-learnings.jsonl"
    jl.write_text("".join(json.dumps(learning_row) + "\n" for learning_row in rows))
    core = core_of(ir)
    monkeypatch.setattr(core, "type_paths", lambda slug, learning_type: [str(doc_path)])
    default_validate = lambda learning_row: {"id": learning_row["id"], "verdict": "valid", "reason": "ok", "file_path": str(doc_path)}
    monkeypatch.setattr(core, "validate", validate or default_validate)
    anchors = {"L1": "line two", "L2": "line one", "L3": "# A"}
    default_draft = lambda learning_row, verdict, content=None, feedback=None: json.dumps(
        {"outcome": "edit", "old_text": anchors[learning_row["id"]], "new_text": anchors[learning_row["id"]] + f"\nadded line for {learning_row['id']}"})

    def draft(learning_row, verdict, content=None, feedback=None):
        return (drafts or {}).get(learning_row["id"], default_draft)(learning_row, verdict, content, feedback)

    monkeypatch.setattr(core, "draft", draft)
    return ir, repo, doc_path, jl


def splitter(req):
    return {"requirements": [{"requirement_id": "R1", "text": req["source"], "source_quote": req["source"]}]}


def checker(req):
    return {"ok": True, "lumped": [], "no_concrete_ask": False, "reason": "ok"}


def propose(ir, jl, repo, ids=None, spl=splitter, chk=checker):
    return ir.propose("demo", ids, jl, repo, spl, chk)


def rows_by_id(jl):
    return {json.loads(line_text)["id"]: json.loads(line_text) for line_text in jl.read_text().splitlines()}


# --- row_updates ---------------------------------------------------------------------------------------------------

def test_row_updates_maps_each_verdict_kind():
    ir = load_ir()
    verdicts = [
        {"learning_id": "A", "verdict": "stale", "reason": "x"},
        {"learning_id": "B", "verdict": "invalid", "reason": "x"},
        {"learning_id": "C", "verdict": "needs-human-review", "reason": "x"},
        {"learning_id": "D", "verdict": "retarget", "reason": "x", "suggested_improves": "other",
         "suggested_improves_type": "agent"},
        {"learning_id": "E", "verdict": "draft-failed", "reason": "x"},
        {"learning_id": "F", "verdict": "stale", "reason": "x"},
    ]
    ups = ir.row_updates(verdicts, ["F"])
    assert ups == [
        {"learning_id": "F", "status": "applied"},
        {"learning_id": "A", "status": "stale"},
        {"learning_id": "B", "status": "invalid"},
        {"learning_id": "C", "status": "needs-human-review"},
        {"learning_id": "D", "improves": "other", "improves_type": "agent"},
    ]


def test_row_updates_first_settling_verdict_wins_per_learning():
    ir = load_ir()
    verdicts = [{"learning_id": "A", "verdict": "draft-failed", "reason": "x"},
                {"learning_id": "A", "verdict": "invalid", "reason": "x"},
                {"learning_id": "A", "verdict": "stale", "reason": "x"}]
    assert ir.row_updates(verdicts, []) == [{"learning_id": "A", "status": "invalid"}]


# --- propose: what is held back, what is written --------------------------------------------------------------------

def test_propose_filters_to_the_requested_ids(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo, ids=["L2"])
    assert proposal["learning_ids"] == ["L2"]
    assert list(proposal["files"]) == [str(doc_path.resolve())]
    assert "added line for L2" in proposal["files"][str(doc_path.resolve())] and "added line for L1" not in proposal["files"][str(doc_path.resolve())]


def test_propose_without_eligible_rows_is_empty(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, rows=[row("L1", status="applied")])
    proposal = propose(ir, jl, repo)
    assert proposal["learning_ids"] == [] and proposal["files"] == {} and proposal["updates"] == [] and proposal["commit_subject"] == ""


def test_misrouted_verdict_becomes_a_retarget_update(tmp_path, monkeypatch):
    def validate(learning_row_2):
        return {"id": learning_row_2["id"], "verdict": "misrouted", "reason": "wrong place", "suggested_improves": "other",
                "suggested_improves_type": "agent"}
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, validate=validate)
    proposal = propose(ir, jl, repo, ids=["L1"])
    assert proposal["files"] == {}
    assert proposal["updates"] == [{"learning_id": "L1", "improves": "other", "improves_type": "agent"}]
    ir.apply(proposal, ir.make_updater(jl))
    learning_row = rows_by_id(jl)["L1"]
    assert learning_row["improves"] == "other" and learning_row["improves_type"] == "agent" and learning_row["status"] == "captured"


def test_valid_without_file_path_goes_to_needs_human_review(tmp_path, monkeypatch):
    def validate(learning_row):
        return {"id": learning_row["id"], "verdict": "valid", "reason": "ok"}
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, validate=validate)
    proposal = propose(ir, jl, repo, ids=["L1"])
    assert proposal["updates"] == [{"learning_id": "L1", "status": "needs-human-review"}]
    ir.apply(proposal, ir.make_updater(jl))
    assert rows_by_id(jl)["L1"]["status"] == "needs-human-review"


def test_draft_failed_leaves_the_row_captured(tmp_path, monkeypatch):
    drafts = {"L1": lambda learning_row, verdict, content, feedback: json.dumps({"outcome": "cannot_do", "reason_code": "needs_other_file",
                                                    "reason": "elsewhere"})}
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, drafts=drafts)
    proposal = propose(ir, jl, repo, ids=["L1"])
    assert proposal["files"] == {} and proposal["updates"] == []
    assert any(verdict["learning_id"] == "L1" and verdict["verdict"] == "draft-failed" for verdict in proposal["verdicts"])
    ir.apply(proposal, ir.make_updater(jl))
    assert rows_by_id(jl)["L1"]["status"] == "captured"
    assert "Not applied" in ir.render(proposal)


def test_render_warns_for_partially_applied_learning():
    ir = load_ir()
    proposal = {"target": "t", "learning_ids": ["L1"], "applied": [], "files": {}, "test_case": None,
         "verdicts": [{"learning_id": "L1", "requirement_id": "r1", "verdict": "applied"},
                      {"learning_id": "L1", "requirement_id": "r2", "verdict": "draft-failed", "reason": "x"}]}
    out = ir.render(proposal)
    assert "Warning: partially applied" in out and "L1 will be marked applied" in out and "r2" in out
    proposal["verdicts"][1]["learning_id"] = "L2"
    assert "partially applied" not in ir.render(proposal)


def test_split_rejection_is_held_until_apply(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    before = jl.read_bytes()

    def reject_l1(req):
        return checker(req) if req["id"] != "L1" else {"ok": False, "lumped": [], "no_concrete_ask": False,
                                                       "reason": "lumped"}
    proposal = propose(ir, jl, repo, chk=reject_l1)
    assert jl.read_bytes() == before
    assert proposal["learning_ids"] == ["L2"]
    assert [learning_row for learning_row in proposal["pending"] if learning_row["learning_id"] == "L1"] == [
        {"learning_id": "L1", "requirements": None, "source": None, "status": "needs-human-review"}]
    ir.apply(proposal, ir.make_updater(jl))
    got = rows_by_id(jl)
    assert got["L1"]["status"] == "needs-human-review" and got["L2"]["status"] == "applied"
    assert got["L2"]["requirements"][0]["requirement_id"] == "R1"


def test_proposal_records_bases_subject_and_repo(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo)
    fp = str(doc_path.resolve())
    assert proposal["version"] == "1.0" and proposal["target"] == "demo" and proposal["repo"] == str(repo.resolve())
    assert proposal["bases"] == {fp: ir.digest(doc_path.read_text())}
    assert proposal["commit_subject"] == "improve(demo): apply learnings"


# --- render ---------------------------------------------------------------------------------------------------------

def test_render_with_no_files_says_so(tmp_path, monkeypatch):
    def validate(learning_row):
        return {"id": learning_row["id"], "verdict": "no_longer_relevant", "reason": "gone", "file_path": str(doc_path)}
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(core_of(ir), "validate", validate)
    shown = ir.render(propose(ir, jl, repo, ids=["L1"]))
    assert "No file changes." in shown and "L1  stale  gone" in shown and shown.endswith("Apply? [y/n]")


def test_render_shows_one_diff_fence_per_file(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    shown = ir.render(propose(ir, jl, repo))
    assert shown.startswith("Proposal for demo: 2 learning(s)")
    assert f"**1. `{doc_path.resolve()}`**" in shown and "```diff" in shown
    assert "+added line for L1" in shown and "+added line for L2" in shown


# --- apply ----------------------------------------------------------------------------------------------------------

def test_apply_writes_files_commits_then_updates_rows(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo)
    calls = []
    sha = ir.apply(proposal, lambda lid, **kw: calls.append((lid, kw)))
    assert sha == git(repo, "rev-parse", "HEAD")
    assert [call[0] for call in calls][-2:] == ["L1", "L2"]
    assert git(repo, "log", "--format=%s", "-1") == "improve(demo): apply learnings"
    assert git(repo, "status", "--porcelain") == ""


def test_apply_refuses_a_file_key_outside_the_candidates(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo)
    evil = tmp_path / "evil.txt"
    proposal["files"][str(evil)] = "pwned\n"
    with pytest.raises(RuntimeError, match="not a valid target"):
        ir.apply(proposal, lambda lid, **kw: None)
    assert not evil.exists()
    assert git(repo, "status", "--porcelain") == ""


def test_apply_is_not_run_by_show(tmp_path, monkeypatch, capsys):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    out = tmp_path / "proposal.json"
    out.write_text(json.dumps(propose(ir, jl, repo)))
    before = doc_path.read_text()
    assert ir.main(["show", str(out)]) == 0
    assert "Apply? [y/n]" in capsys.readouterr().out
    assert doc_path.read_text() == before


# --- the CLI over a stub claude binary --------------------------------------------------------------------------------

STUB = """#!/usr/bin/env python3
import json, os, re, sys
prompt = sys.argv[sys.argv.index("-p") + 1]
if prompt.startswith("ROLE: splitter"):
    src = json.loads(sys.stdin.read())["source"]
    print(json.dumps({"requirements": [{"requirement_id": "R1", "text": src, "source_quote": src}]}))
elif prompt.startswith("ROLE: split-checker"):
    sys.stdin.read()
    print(json.dumps({"ok": True, "lumped": [], "no_concrete_ask": False, "reason": "ok"}))
elif "You are a learning validation agent" in prompt:
    lid = re.search(r"^  id: (\\S+)", prompt, re.M).group(1)
    print(json.dumps({"id": lid, "verdict": "valid", "reason": "ok", "file_path": os.environ["STUB_TARGET"]}))
elif "You are drafting ONE requirement" in prompt:
    print(json.dumps({"outcome": "edit", "old_text": "line two", "new_text": "line two\\nadded by the stub"}))
elif prompt.startswith("You are the blind verifier"):
    added = [l[1:] for l in prompt.split("<diff>")[1].splitlines() if l.startswith("+") and not l.startswith("+++")]
    print(json.dumps({"verdict": "valid", "quote": added[0], "reason": "ok", "extras": []}))
else:
    sys.exit("unknown prompt")
"""


def test_cli_propose_show_apply_with_stub_claude(tmp_path, monkeypatch, capsys):
    ir = load_ir()
    repo, doc_path = make_repo(tmp_path)
    target = repo / "skills" / "demo" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("# A\nline one\nline two\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "skill")
    stub = tmp_path / "claude"
    stub.write_text(STUB)
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    jl = tmp_path / "unified-learnings.jsonl"
    jl.write_text(json.dumps(row("L1")) + "\n")
    monkeypatch.chdir(repo)
    monkeypatch.setenv("CLAUDE_BIN", str(stub))
    monkeypatch.setenv("LANE_SHARED_ROOT", str(repo))
    monkeypatch.setenv("STUB_TARGET", str(target))
    monkeypatch.setenv("INTERACTIVE_LEARNINGS", str(jl))
    prop = tmp_path / "proposal.json"
    assert ir.main(["propose", "demo", "all", str(prop)]) == 0
    out = capsys.readouterr().out
    assert "Proposal for demo: 1 learning(s)" in out and "+added by the stub" in out
    assert "added by the stub" not in target.read_text()
    assert ir.main(["show", str(prop)]) == 0
    assert "Apply? [y/n]" in capsys.readouterr().out
    assert ir.main(["apply", str(prop)]) == 0
    assert capsys.readouterr().out.startswith("committed ")
    assert "added by the stub" in target.read_text()
    row_after = rows_by_id(jl)["L1"]
    assert row_after["status"] == "applied"
    assert row_after["applied_quote"] == "added by the stub"
    assert list(Draft7Validator(json.loads(SCHEMA.read_text())).iter_errors(row_after)) == []
    assert row_after["applied_quote"] in target.read_text()


def test_cli_usage_exits_on_unknown_command():
    ir = load_ir()
    with pytest.raises(SystemExit):
        ir.main(["frobnicate"])
    with pytest.raises(SystemExit):
        ir.main([])


# --- applied_quote: the quote of applied text kept on the row ---------------------------------------------------------

def test_pick_quote_skips_lines_already_elsewhere_in_original_file():
    ir = load_ir()
    original = "a\nthe longest line that already exists elsewhere\nb"
    assert ir.pick_quote("a", "a\nthe longest line that already exists elsewhere\nbrand new added line",
                         original) == "brand new added line"
    assert ir.pick_quote("a", "the longest line that already exists elsewhere", original) is None


def test_pick_quote_takes_longest_added_line_and_caps_it():
    ir = load_ir()
    assert ir.pick_quote("a\nb", "a\n  new longer line  \nb\nshort") == "new longer line"
    assert ir.pick_quote("a", "a\n" + "x" * 300) == "x" * ir.QUOTE_MAX
    # an in-line change makes its line new
    assert ir.pick_quote("see foo bar here", "see foo baz here") == "see foo baz here"
    # nothing added: a line already in the old text is never a quote
    assert ir.pick_quote("existing long line", "existing long line") is None
    # too short to prove anything
    assert ir.pick_quote("a", "a\nshort") is None
    assert ir.pick_quote("a", "") is None
    assert ir.pick_quote("a", "   \n  ") is None


def _edit(old, new):
    return json.dumps({"old_text": old, "new_text": new})


def test_learning_whose_edit_adds_no_new_line_borrows_a_sibling_quote_on_the_same_file(tmp_path):
    ir = load_ir()
    # T-0834: a cluster shares one diff. The second learning's edit repeats a line the first already added, so it has no
    # quote of its own; without one the write-back can never verify it and the row stays applied with no merged_sha.
    fp = str(tmp_path / "SKILL.md")
    contents = {fp: "intro\nUse a guarded plain rm, never the force flag, for cleanup.\n"}
    verdicts = [{"learning_id": "A", "requirement_id": "R1", "verdict": "applied", "file_path": fp},
                {"learning_id": "B", "requirement_id": "R1", "verdict": "applied", "file_path": fp}]
    line = "Use a guarded plain rm, never the force flag, for cleanup."
    edits = {("A", "R1"): _edit("intro", "intro\n" + line), ("B", "R1"): _edit(line, line)}
    quotes = ir.applied_quotes(verdicts, edits, contents, originals={fp: "intro\n"})
    assert quotes == {"A": line, "B": line}


def test_no_quote_is_borrowed_from_another_file(tmp_path):
    ir = load_ir()
    a, b = str(tmp_path / "a.md"), str(tmp_path / "b.md")
    contents = {a: "intro\nA brand new line added for learning A.\n", b: "same\n"}
    verdicts = [{"learning_id": "A", "requirement_id": "R1", "verdict": "applied", "file_path": a},
                {"learning_id": "B", "requirement_id": "R1", "verdict": "applied", "file_path": b}]
    edits = {("A", "R1"): _edit("intro", "intro\nA brand new line added for learning A."), ("B", "R1"): _edit("same", "same")}
    quotes = ir.applied_quotes(verdicts, edits, contents, originals={a: "intro\n", b: "same\n"})
    assert quotes == {"A": "A brand new line added for learning A."}


def test_row_updates_carries_the_quote_only_for_applied_rows():
    ir = load_ir()
    verdicts = [{"learning_id": "A", "verdict": "applied", "reason": "ok"},
                {"learning_id": "B", "verdict": "applied", "reason": "ok"}]
    ups = ir.row_updates(verdicts, ["A", "B"], {"A": "quote a", "Z": "ignored"})
    assert ups == [{"learning_id": "A", "status": "applied", "applied_quote": "quote a"},
                   {"learning_id": "B", "status": "applied"}]


def test_propose_records_a_quote_per_applied_learning_found_in_the_new_file(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo)
    quotes = {update["learning_id"]: update.get("applied_quote") for update in proposal["updates"]}
    assert quotes == {"L1": "added line for L1", "L2": "added line for L2"}
    assert all(quote in proposal["files"][str(doc_path.resolve())] for quote in quotes.values())


def test_apply_writes_the_quote_through_update_learning_and_the_row_validates(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo)
    sha = ir.apply(proposal, ir.make_updater(str(jl)))
    rows = rows_by_id(jl)
    validator = Draft7Validator(json.loads(SCHEMA.read_text()))
    for lid in ("L1", "L2"):
        assert rows[lid]["status"] == "applied"
        assert rows[lid]["applied_quote"] == f"added line for {lid}"
        assert list(validator.iter_errors(rows[lid])) == []
        assert rows[lid]["applied_quote"] in git(repo, "show", f"{sha}:a.md")


def test_apply_passes_the_quote_to_the_updater(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo)
    calls = []
    ir.apply(proposal, lambda lid, **kw: calls.append((lid, kw)))
    got = {lid: kw for lid, kw in calls if kw.get("status") == "applied"}
    assert got["L1"]["applied_quote"] == "added line for L1" and got["L2"]["applied_quote"] == "added line for L2"


def test_updater_passes_applied_quote_as_single_argv_item(monkeypatch, tmp_path):
    ir = load_ir()
    seen = []

    def fake_run(args, **kw):
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(ir.subprocess, "run", fake_run)
    ir.make_updater(str(tmp_path / "unified-learnings.jsonl"))("L1", applied_quote="---")
    assert "--applied-quote=---" in seen[0]
    assert "--applied-quote" not in seen[0]


def test_cli_apply_sets_shared_root_from_the_proposal_repo(tmp_path, monkeypatch):
    ir = load_ir()
    repo = tmp_path / "other"
    (repo / "claude-code-shared").mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    prop = tmp_path / "p.json"
    prop.write_text(json.dumps({"repo": str(repo), "learnings": str(tmp_path / "l.jsonl")}))
    seen = {}
    monkeypatch.delenv("LANE_SHARED_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ir, "make_updater", lambda *args, **kwargs: None)
    monkeypatch.setattr(ir, "apply", lambda *args, **kwargs: seen.setdefault("root", __import__("os").environ.get("LANE_SHARED_ROOT")))
    assert ir.main(["apply", str(prop)]) == 0
    assert seen["root"] == str(repo.resolve() / "claude-code-shared")
    monkeypatch.delenv("LANE_SHARED_ROOT", raising=False)


# --- applied_at: stamped when a row moves to applied ----------------------------------------------------------------

ISO_UTC = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z$"


def test_apply_stamps_applied_at_on_applied_rows_only(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo)
    calls = []
    ir.apply(proposal, lambda lid, **kw: calls.append((lid, kw)))
    applied = [kw for _, kw in calls if kw.get("status") == "applied"]
    assert len(applied) == 2
    import re
    assert all(re.match(ISO_UTC, kw["applied_at"]) for kw in applied)
    assert all(not kw.get("applied_at") for _, kw in calls if kw.get("status") != "applied")


def test_apply_writes_iso_applied_at_on_the_row_and_it_validates(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo)
    ir.apply(proposal, ir.make_updater(str(jl)))
    rows = rows_by_id(jl)
    validator = Draft7Validator(json.loads(SCHEMA.read_text()))
    import re
    for lid in ("L1", "L2"):
        assert re.match(ISO_UTC, rows[lid]["applied_at"])
        assert list(validator.iter_errors(rows[lid])) == []


def test_apply_does_not_stamp_applied_at_on_non_applied_rows(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch,
                                   validate=lambda r: {"id": r["id"], "verdict": "valid", "reason": "ok"})
    proposal = propose(ir, jl, repo, ids=["L1"])
    assert proposal["updates"] == [{"learning_id": "L1", "status": "needs-human-review"}]
    ir.apply(proposal, ir.make_updater(str(jl)))
    assert all("applied_at" not in r for r in rows_by_id(jl).values())


def test_updater_passes_applied_at_to_update_learning(monkeypatch, tmp_path):
    ir = load_ir()
    seen = []
    monkeypatch.setattr(ir.subprocess, "run", lambda args, **kw: seen.append(args) or subprocess.CompletedProcess(args, 0, "", ""))
    ir.make_updater(str(tmp_path / "unified-learnings.jsonl"))("L1", status="applied", applied_at="2026-11-17T18:30:00Z")
    assert "--applied-at=2026-11-17T18:30:00Z" in seen[0]



# --- triage: validator-only pass when a target is picked ---------------------------------------------------------------

import datetime as dt

NOW = dt.datetime(2026, 11, 17, 12, 0, tzinfo=dt.timezone.utc)


def days_ago(count):
    return (NOW - dt.timedelta(days=count)).strftime("%Y-%m-%dT%H:%M:%SZ")


def stale_validate(learning_row):
    return {"id": learning_row["id"], "verdict": "no_longer_relevant", "reason": "gone"}


def counting(fn, seen):
    def run(learning_row):
        seen.append(learning_row["id"])
        return fn(learning_row)
    return run


def test_triage_runs_the_validator_and_no_drafting_stage(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch)
    core = core_of(ir)
    drafted, split, validated = [], [], []
    monkeypatch.setattr(core, "draft", lambda *args, **kw: drafted.append(args))
    monkeypatch.setattr(core, "draft_stage", lambda *args, **kw: drafted.append(args))
    monkeypatch.setattr(ir.requirement_split, "split_rows", lambda *args, **kw: split.append(args))
    monkeypatch.setattr(core, "validate", counting(stale_validate, validated))
    doc = ir.triage("demo", jl, now=NOW)
    assert validated == ["L1", "L2"] and drafted == [] and split == []
    assert doc["learning_ids"] == ["L1", "L2"]
    assert "stale: 2" in ir.render_triage(doc) and "[y/n]" in ir.render_triage(doc)


def test_triage_n_leaves_rows_captured_and_stamps_nothing(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, validate=stale_validate)
    before = jl.read_bytes()
    outcome = ir.run_all_triage(["demo"], jl, confirm=lambda doc: False, update=ir.make_updater(jl), now=NOW)
    assert outcome == {"demo": "declined"}
    assert jl.read_bytes() == before
    assert all(r["status"] == "captured" and "triaged_at" not in r for r in rows_by_id(jl).values())


def test_triage_y_stamps_every_row_and_writes_verdict_statuses(tmp_path, monkeypatch):
    doc_path = tmp_path / "repo" / "a.md"

    def validate(learning_row):
        return stale_validate(learning_row) if learning_row["id"] == "L1" else {
            "id": learning_row["id"], "verdict": "valid", "reason": "ok", "file_path": str(doc_path)}
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, validate=validate)
    doc = ir.triage("demo", jl, now=NOW)
    ir.apply_triage(doc, ir.make_updater(jl))
    got = rows_by_id(jl)
    assert got["L1"]["status"] == "stale" and got["L2"]["status"] == "captured"
    validator = Draft7Validator(json.loads(SCHEMA.read_text()))
    for lid in ("L1", "L2"):
        assert got[lid]["triaged_at"] == "2026-11-17T12:00:00Z"
        assert list(validator.iter_errors(got[lid])) == []


def test_triage_skips_rows_inside_30_days_and_retriages_older(tmp_path, monkeypatch):
    rows = [row("L1", triaged_at=days_ago(5)), row("L2", triaged_at=days_ago(29)),
            row("L3", triaged_at=days_ago(31)), row("L4", triaged_at=days_ago(90)), row("L5")]
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, rows=rows)
    seen = []
    doc = ir.triage("demo", jl, validate=counting(stale_validate, seen), now=NOW)
    # validate runs under pmap, so call order is not stable; only the set is.
    assert sorted(seen) == ["L3", "L4", "L5"]
    assert doc["skipped"] == ["L1", "L2"]


def test_run_all_triages_each_target_when_reached_with_one_confirm_each(tmp_path, monkeypatch):
    rows = [row("A1", improves="alpha"), row("A2", improves="alpha"), row("B1", improves="beta")]
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, rows=rows, validate=stale_validate)
    events = []
    outcome = ir.run_all_triage(
        ["alpha", "beta", "gamma"], jl,
        confirm=lambda doc: events.append(("confirm", doc["target"])) or True,
        update=ir.make_updater(jl), work=lambda target: events.append(("work", target)), now=NOW)
    assert events == [("confirm", "alpha"), ("work", "alpha"), ("confirm", "beta"), ("work", "beta"), ("work", "gamma")]
    assert outcome == {"alpha": "triaged", "beta": "triaged", "gamma": "none"}
    assert all(r["triaged_at"] for r in rows_by_id(jl).values())


def test_pick_cli_writes_triage_file_and_apply_stamps(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, validate=stale_validate)
    monkeypatch.setenv("INTERACTIVE_LEARNINGS", str(jl))
    out = tmp_path / "triage.json"
    assert ir.main(["pick", "demo", str(out)]) == 0
    assert json.loads(out.read_text())["kind"] == "triage"
    assert all("triaged_at" not in r for r in rows_by_id(jl).values())
    assert ir.main(["apply", str(out)]) == 0
    assert all(r["triaged_at"] and r["status"] == "stale" for r in rows_by_id(jl).values())


# --- owner pass: untargeted rows are triaged through null_target_retry ----------------------------------------------------

SKILL_MD = Path(__file__).resolve().parents[2] / "skills" / "improve-skill-learnings" / "SKILL.md"


def untargeted(learning_id, **kw):
    return row(learning_id, type="attribution", improves=None, confidence="candidate", **kw)


def owner_setup(tmp_path, monkeypatch, extra=None):
    rows = [row("L1")] + (extra if extra is not None else [untargeted("U1"), untargeted("U2")])
    return setup(tmp_path, monkeypatch, rows=rows)


def owner_stub(owners, seen=None):
    def run(rows):
        if seen is not None:
            seen.append([item["id"] for item in rows])
        return {item["id"]: owners[item["id"]] for item in rows if item["id"] in owners}
    return run


def test_owner_pass_promotes_candidate_to_confirmed_and_leaves_failures_candidate(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = owner_setup(tmp_path, monkeypatch)
    skill_before = doc_path.read_bytes()
    doc = ir.triage("demo", jl, now=NOW, owner=owner_stub({"U1": "to-tasks"}))
    assert doc["owner_ids"] == ["U1", "U2"]
    assert doc["owner_updates"] == [{"learning_id": "U1", "improves": "to-tasks", "improves_type": "skill", "confidence": "confirmed"}]
    summary = ir.render_triage(doc)
    assert "Owner pass" in summary and "1 got an owner" in summary and "1 stay candidate and unowned" in summary
    assert summary.count("[y/n]") == 1
    ir.apply_triage(doc, ir.make_updater(jl))
    got = rows_by_id(jl)
    assert (got["U1"]["improves"], got["U1"]["confidence"]) == ("to-tasks", "confirmed")
    assert (got["U2"]["improves"], got["U2"]["confidence"]) == (None, "candidate")
    validator = Draft7Validator(json.loads(SCHEMA.read_text()))
    for lid in ("U1", "U2"):
        assert got[lid]["status"] == "captured" and got[lid]["triaged_at"] == "2026-11-17T12:00:00Z"
        assert list(validator.iter_errors(got[lid])) == []
    assert doc_path.read_bytes() == skill_before


def test_owner_pass_applies_nothing_and_stamps_nothing_on_n(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = owner_setup(tmp_path, monkeypatch)
    before = jl.read_bytes()
    seen = []
    outcome = ir.run_all_triage(["demo"], jl, confirm=lambda doc: False, update=ir.make_updater(jl), now=NOW,
                                owner=owner_stub({"U1": "to-tasks"}, seen))
    assert outcome == {"demo": "declined"} and seen == [["U1", "U2"]]
    assert jl.read_bytes() == before


def test_owner_pass_stamps_every_tried_row_and_a_second_run_skips_them(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = owner_setup(tmp_path, monkeypatch)
    ir.apply_triage(ir.triage("demo", jl, now=NOW, owner=owner_stub({"U1": "to-tasks"})), ir.make_updater(jl))
    seen = []
    again = ir.triage("demo", jl, now=NOW, owner=owner_stub({"U1": "to-tasks"}, seen))
    assert seen == [] and again["owner_ids"] == [] and again["owner_skipped"] == ["U2"]
    assert "Owner pass" not in ir.render_triage(again)


def test_owner_pass_retries_a_row_stamped_over_30_days_ago(tmp_path, monkeypatch):
    extra = [untargeted("U1", triaged_at=days_ago(5)), untargeted("U2", triaged_at=days_ago(31)), untargeted("U3")]
    ir, repo, doc_path, jl = owner_setup(tmp_path, monkeypatch, extra)
    seen = []
    doc = ir.triage("demo", jl, now=NOW, owner=owner_stub({}, seen))
    assert seen == [["U2", "U3"]] and doc["owner_skipped"] == ["U1"]


def test_owner_pass_only_untargeted_captured_rows(tmp_path, monkeypatch):
    extra = [untargeted("U1"), untargeted("U2", status="applied"), row("T1", improves="other")]
    ir, repo, doc_path, jl = owner_setup(tmp_path, monkeypatch, extra)
    seen = []
    ir.triage("demo", jl, now=NOW, owner=owner_stub({}, seen))
    assert seen == [["U1"]]


def test_run_all_runs_the_owner_pass_once_in_the_first_summary(tmp_path, monkeypatch):
    rows = [row("A1", improves="alpha"), row("B1", improves="beta"), untargeted("U1")]
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, rows=rows, validate=stale_validate)
    seen, docs = [], []
    ir.run_all_triage(["alpha", "beta"], jl, confirm=lambda doc: docs.append(doc) or True, update=ir.make_updater(jl),
                      now=NOW, owner=owner_stub({"U1": "tdd"}, seen))
    assert seen == [["U1"]]
    assert [doc["owner_ids"] for doc in docs] == [["U1"], []]
    assert rows_by_id(jl)["U1"]["improves"] == "tdd"


def test_untargeted_rows_alone_still_ask_the_one_y_n(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, rows=[untargeted("U1")])
    doc = ir.triage("empty-target", jl, now=NOW, owner=owner_stub({}))
    assert doc["learning_ids"] == [] and "Nothing to triage" not in ir.render_triage(doc)


def test_triage_calls_null_target_retry_for_the_owner_pass(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = owner_setup(tmp_path, monkeypatch)
    calls = []
    proposer, judge = (lambda req: {}), (lambda req: {})
    monkeypatch.setattr(ir, "owner_agents", lambda: (proposer, judge))
    monkeypatch.setattr(ir.null_target_retry, "owner_pass",
                        lambda rows, prop, jdg, skills, **kw: calls.append((rows, prop, jdg, skills, kw)) or {"U1": "pr-code-review"})
    doc = ir.triage("demo", jl, now=NOW)
    assert len(calls) == 1
    rows, prop, jdg, skills, kw = calls[0]
    assert [item["id"] for item in rows] == ["U1", "U2"] and prop is proposer and jdg is judge
    assert skills.name == "skills"
    assert kw["max_rows"] == ir.config.NULL_TARGET_RETRY_MAX_ROWS
    assert kw["retried_path"] == ir.null_target_retry.default_retried_path()
    assert kw["pmap"] is ir.validator_stage.pmap
    assert doc["owner_updates"][0]["improves"] == "pr-code-review"


def gate_skills_dir(ir, tmp_path):
    skills = tmp_path / "gate-skills"
    for slug in ir.config.OWNER_PASS_GATE_SKILLS:
        (skills / slug).mkdir(parents=True)
        (skills / slug / "SKILL.md").write_text(f"{slug} skill")
    return skills


def test_owner_stage_caps_the_rows_tried_and_stamps_only_those(tmp_path, monkeypatch):
    extra = [untargeted(f"U{index}") for index in range(1, 8)]
    ir, repo, doc_path, jl = owner_setup(tmp_path, monkeypatch, extra)
    monkeypatch.setattr(ir.config, "NULL_TARGET_RETRY_MAX_ROWS", 3)
    skills = gate_skills_dir(ir, tmp_path)
    seen = []
    doc = ir.triage("demo", jl, now=NOW, owner=owner_stub({}, seen), skills_dir=skills)
    assert seen == [["U1", "U2", "U3"]] and doc["owner_ids"] == ["U1", "U2", "U3"]
    assert doc["owner_skipped"] == ["U4", "U5", "U6", "U7"]
    ir.apply_triage(doc, ir.make_updater(jl))
    got = rows_by_id(jl)
    assert got["U3"]["triaged_at"] == "2026-11-17T12:00:00Z" and "triaged_at" not in got["U4"]
    again = ir.triage("demo", jl, now=NOW, owner=owner_stub({}, seen), skills_dir=skills)
    assert again["owner_ids"] == ["U4", "U5", "U6"]


def test_owner_stage_real_path_remembers_unowned_rows_so_n_does_not_repeat_the_pass(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = owner_setup(tmp_path, monkeypatch)
    skills = gate_skills_dir(ir, tmp_path)
    calls = []
    monkeypatch.setattr(ir, "owner_agents", lambda: ((lambda req: calls.append(req["id"]) or {"improves": None}), (lambda req: {})))
    first = ir.owner_stage(jl, NOW, skills_dir=skills)
    assert first["owner_ids"] == ["U1", "U2"] and sorted(calls) == ["U1", "U2"]
    second = ir.owner_stage(jl, NOW, skills_dir=skills)  # user said n: nothing stamped, memo holds
    assert len(calls) == 2 and second["owner_ids"] == [] and second["owner_skipped"] == ["U1", "U2"]


def test_owner_agents_are_two_separate_calls(monkeypatch):
    ir = load_ir()
    monkeypatch.setattr(ir, "role_agent", lambda prompt_file, model: object())
    proposer, judge = ir.owner_agents()
    assert proposer is not judge


def test_skill_md_documents_the_owner_pass_and_its_caller():
    text = SKILL_MD.read_text()
    assert "null_target_retry" in text and "owner pass" in text.lower()


def test_updater_passes_confidence_to_update_learning(tmp_path, monkeypatch):
    ir = load_ir()
    seen = []
    monkeypatch.setattr(ir.subprocess, "run", lambda args, **kw: seen.append(args) or subprocess.CompletedProcess(args, 0, "", ""))
    ir.make_updater(str(tmp_path / "unified-learnings.jsonl"))("U1", improves="tdd", confidence="confirmed")
    assert seen[0][seen[0].index("--confidence"):] == ["--confidence", "confirmed"]


# --- candidate rows: labeled in the picker, otherwise the same -------------------------------------------------------

def test_picker_labels_candidate_rows_only(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, rows=[row("L1"), row("L2", confidence="candidate")])
    lines = ir.picker_lines(ir.interactive_rows(jl, "demo"))
    assert len(lines) == 2
    assert "[inferred lesson]" not in lines[0]
    assert lines[1].endswith("[inferred lesson]")


def test_candidate_rows_flow_through_propose_and_apply(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, rows=[row("L1"), row("L2", confidence="candidate")])
    proposal = propose(ir, jl, repo, ids=["L2"])
    assert proposal["learning_ids"] == ["L2"]
    assert proposal["files"]
    ir.apply(proposal, ir.make_updater(str(jl)))
    assert rows_by_id(jl)["L2"]["status"] == "applied"


def test_apply_end_to_end_quote_in_new_file_and_single_learning_ids_trailer(tmp_path, monkeypatch):
    ir, repo, doc_path, jl = setup(tmp_path, monkeypatch, rows=[row("L1")])
    before = (Path(__file__).resolve().parents[2] / "learnings" / "unified-learnings.jsonl").read_bytes()
    proposal = propose(ir, jl, repo)
    sha = ir.apply(proposal, ir.make_updater(str(jl)))
    saved = rows_by_id(jl)["L1"]
    assert saved["status"] == "applied" and saved["applied_quote"]
    assert saved["applied_quote"] in doc_path.read_text()
    assert saved["applied_quote"] in git(repo, "show", f"{sha}:a.md")
    message = git(repo, "log", "-1", "--format=%B", sha)
    assert [line for line in message.splitlines() if line.lower().startswith("learning-ids:")] == ["Learning-Ids: L1"]
    assert git(repo, "log", "-1", "--format=%(trailers:key=Learning-Ids,valueonly)", sha).strip() == "L1"
    assert (Path(__file__).resolve().parents[2] / "learnings" / "unified-learnings.jsonl").read_bytes() == before
