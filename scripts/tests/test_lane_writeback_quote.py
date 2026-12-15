"""lane_writeback with the stored quote: a merged PR's learning is applied only when its applied_quote is present at the
merged sha in a file the learning's commit changed; a missing quote returns the learning to eligible.

Everything runs against tmp dirs: a tmp learnings dir, the per-test LANE_STATE_DIR (conftest), and stubbed quote and
file lookups. The real-git tests build their own tmp repo.
"""
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

import lane_wb_support as support

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_wbq", lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wb = _load("lane_writeback")
config = _load("config")

UNIFIED = "unified-learnings.jsonl"
SHA = "abc123def456"
LANE = "learnings-lane/skill-x"
APPLIED_QUOTE = support.QUOTE


def make(tmp_path, monkeypatch, ids=("L1", "L2"), quote=APPLIED_QUOTE, **extra):
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    rows = []
    for learning_id in ids:
        row = {"schema_version": "2", "id": learning_id, "timestamp": "2026-10-01T00:00:00Z", "type": "self",
               "reported_by": "t", "improves": "skill-x", "improves_type": "skill",
               "cause": "general_best_practice", "cause_label": None, "problem": "p",
               "why_missed": "w", "lesson": "l", "fix": "f",
               "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
               "confidence": "confirmed", "status": "captured", **extra}
        if quote:
            row["applied_quote"] = quote
        rows.append(row)
    (tmp_path / UNIFIED).write_text("".join(json.dumps(learning_row) + "\n" for learning_row in rows))


def rows(tmp_path):
    return {learning_row["id"]: learning_row for learning_row in config.read_jsonl(tmp_path / UNIFIED)}


def pr(**kw):
    return support.change(sha=SHA, **kw)


def test_merged_with_the_stored_quote_present_applies_with_merged_sha(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    calls = support.quotes_present(monkeypatch, wb)
    res = wb.writeback(lambda: [pr()], tmp_path)
    assert res == {"applied": ["L1", "L2"], "rejected": [], "errors": []}
    ledger_rows = rows(tmp_path)
    assert all(ledger_rows[learning_id]["status"] == "applied" and ledger_rows[learning_id]["merged_sha"] == SHA for learning_id in ledger_rows)
    assert {call[2] for call in calls} == {SHA} and {call[0] for call in calls} == {APPLIED_QUOTE} and {call[1] for call in calls} == {support.FILE}


def test_merged_with_the_stored_quote_missing_returns_the_learning_to_eligible(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    support.quotes_present(monkeypatch, wb, missing=(support.FILE,))
    res = wb.writeback(lambda: [pr()], tmp_path)
    assert res["applied"] == [] and res["returned"] == ["L1", "L2"] and res["errors"] == []
    ledger_rows = rows(tmp_path)
    assert all(ledger_rows[learning_id]["status"] == "captured" and "merged_sha" not in ledger_rows[learning_id] for learning_id in ledger_rows)


def test_only_the_learning_whose_quote_is_missing_is_returned(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    wb._update(["--id", "L1", "--applied-quote", "OTHER LINE"], dict(os.environ))
    monkeypatch.setattr(wb, "default_quote_check",
                        lambda repo: lambda quote, path, sha: {"ok": quote == APPLIED_QUOTE, "reason": "quote not found"})
    monkeypatch.setattr(wb, "default_changed_paths", lambda repo: lambda file_path, lid: [support.FILE])
    res = wb.writeback(lambda: [pr()], tmp_path)
    assert res["applied"] == ["L2"] and res["returned"] == ["L1"]
    ledger_rows = rows(tmp_path)
    assert ledger_rows["L1"]["status"] == "captured" and ledger_rows["L2"]["status"] == "applied" and ledger_rows["L2"]["merged_sha"] == SHA


def test_a_stale_row_whose_quote_is_missing_goes_back_to_captured(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",))
    support.quotes_present(monkeypatch, wb, missing=(support.FILE,))
    wb._update(["--id", "L1", "--status", "stale"], dict(os.environ))
    res = wb.writeback(lambda: [pr(ids=["L1"])], tmp_path)
    assert res["returned"] == ["L1"] and rows(tmp_path)["L1"]["status"] == "captured"


def test_quote_in_any_changed_file_is_enough(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",))
    calls = support.quotes_present(monkeypatch, wb, missing=("skills/a.md",), files=["skills/a.md", "skills/b.md"])
    res = wb.writeback(lambda: [pr(ids=["L1"])], tmp_path)
    assert res["applied"] == ["L1"]
    assert [call[1] for call in calls] == ["skills/a.md", "skills/b.md"]


def test_a_row_with_no_stored_quote_is_returned_without_a_check(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",), quote=None)
    calls = support.quotes_present(monkeypatch, wb)
    res = wb.writeback(lambda: [pr(ids=["L1"])], tmp_path)
    assert res["applied"] == [] and res["returned"] == ["L1"] and calls == []
    assert rows(tmp_path)["L1"]["status"] == "captured"


def test_a_learning_whose_commit_changed_no_file_is_returned(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",))
    support.quotes_present(monkeypatch, wb, files=[])
    monkeypatch.setattr(wb, "default_changed_paths", lambda repo: lambda path, lid: [])
    res = wb.writeback(lambda: [pr(ids=["L1"])], tmp_path)
    assert res["returned"] == ["L1"] and res["applied"] == []


def test_returned_learning_is_checked_again_but_never_changed_twice(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    support.quotes_present(monkeypatch, wb, missing=(support.FILE,))
    wb.writeback(lambda: [pr()], tmp_path)
    after = (tmp_path / UNIFIED).read_text()
    wb.writeback(lambda: [pr()], tmp_path)
    assert (tmp_path / UNIFIED).read_text() == after


def test_second_pass_over_an_applied_pr_changes_nothing_and_checks_nothing(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    calls = support.quotes_present(monkeypatch, wb)
    wb.writeback(lambda: [pr()], tmp_path)
    after = (tmp_path / UNIFIED).read_text()
    call_count = len(calls)
    res = wb.writeback(lambda: [pr()], tmp_path)
    assert res == {"applied": [], "rejected": [], "errors": []}
    assert (tmp_path / UNIFIED).read_text() == after and len(calls) == call_count


def test_rejected_learning_is_skipped(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",), status="rejected", reason="no")
    calls = support.quotes_present(monkeypatch, wb)
    res = wb.writeback(lambda: [pr(ids=["L1"])], tmp_path)
    assert res == {"applied": [], "rejected": [], "errors": []} and calls == []


# --- a row the interactive flow already marked applied (status applied, no merged_sha yet) ------------------------

def test_interactive_applied_row_gets_its_merged_sha_when_the_quote_is_present(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",), status="applied")
    support.quotes_present(monkeypatch, wb)
    res = wb.writeback(lambda: [pr(ids=["L1"])], tmp_path)
    assert res["applied"] == ["L1"]
    assert rows(tmp_path)["L1"]["status"] == "applied" and rows(tmp_path)["L1"]["merged_sha"] == SHA


def test_interactive_applied_row_returns_to_eligible_when_the_quote_is_missing(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",), status="applied")
    support.quotes_present(monkeypatch, wb, missing=(support.FILE,))
    res = wb.writeback(lambda: [pr(ids=["L1"])], tmp_path)
    assert res["returned"] == ["L1"] and res["applied"] == []
    assert rows(tmp_path)["L1"]["status"] == "captured"


def test_applied_row_with_no_stored_quote_is_left_alone(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",), quote=None, status="applied")
    calls = support.quotes_present(monkeypatch, wb)
    before = (tmp_path / UNIFIED).read_text()
    res = wb.writeback(lambda: [pr(ids=["L1"])], tmp_path)
    assert res == {"applied": [], "rejected": [], "errors": []} and calls == []
    assert (tmp_path / UNIFIED).read_text() == before


def test_a_too_short_quote_is_returned_without_a_check(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",), quote="a. ")
    calls = support.quotes_present(monkeypatch, wb)
    res = wb.writeback(lambda: [pr(ids=["L1"])], tmp_path)
    assert res["applied"] == [] and res["returned"] == ["L1"] and calls == []


# --- real git ---------------------------------------------------------------------------------------------------

def _git(repo, *git_args):
    return subprocess.run(["git", *git_args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def _repo(tmp_path, present):
    repo = tmp_path / "repo"
    (repo / "skills/x").mkdir(parents=True)
    (repo / "skills/y").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "skills/x/SKILL.md").write_text("head\n")
    (repo / "skills/y/SKILL.md").write_text("other file\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    (repo / "skills/x/SKILL.md").write_text("head\n" + (APPLIED_QUOTE if present else "something else") + "\n")
    _git(repo, "add", "-A")
    msg = "change\n\nLearning-Ids: L1"
    _git(repo, "commit", "-qm", msg)
    return repo, _git(repo, "rev-parse", "HEAD"), msg


@pytest.mark.parametrize("present", [True, False])
def test_default_checks_read_the_listed_file_at_the_merged_sha(tmp_path, monkeypatch, present):
    ldir = tmp_path / "l"
    ldir.mkdir()
    make(ldir, monkeypatch, ids=("L1",))
    repo, sha, msg = _repo(tmp_path, present)
    change_record = pr(merge_sha=sha, ids=["L1"])
    res = wb.writeback(lambda: [change_record], ldir, repo=repo)
    assert res["errors"] == []
    assert (res["applied"] == ["L1"]) is present and (res.get("returned") == ["L1"]) is (not present)


def test_default_changed_paths_are_the_record_touched_paths():
    paths = wb.default_changed_paths("/r")
    assert paths(pr(touched_paths=["a.md", "b.md"]), "L1") == ["a.md", "b.md"]
    assert paths({"merge_sha": "M"}, "L1") == []


def test_a_quote_already_in_the_file_before_the_merge_is_not_applied(tmp_path, monkeypatch):
    """The quote must be absent at merge_sha^: a line that was already there proves nothing was added."""
    ldir = tmp_path / "l"
    ldir.mkdir()
    make(ldir, monkeypatch, ids=("L1",))
    repo = tmp_path / "repo"
    (repo / "skills/x").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "skills/x/SKILL.md").write_text("head\n" + APPLIED_QUOTE + "\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    (repo / "skills/x/SKILL.md").write_text("head\n" + APPLIED_QUOTE + "\nunrelated\n")
    _git(repo, "add", "-A")
    msg = "change\n\nLearning-Ids: L1"
    _git(repo, "commit", "-qm", msg)
    sha = _git(repo, "rev-parse", "HEAD")
    pr_record = pr(merge_sha=sha, ids=["L1"])
    res = wb.writeback(lambda: [pr_record], ldir, repo=repo)
    assert res["applied"] == [] and res.get("returned") == ["L1"]


def test_rebase_merge_checks_the_quote_against_the_pr_base_not_the_merge_parent(tmp_path, monkeypatch):
    """Rebase merge: merge_sha is the last PR commit, so merge_sha^ already holds a quote added by an earlier PR
    commit. With base_sha set, the quote is checked against the base and the learning is applied."""
    ldir = tmp_path / "l"
    ldir.mkdir()
    make(ldir, monkeypatch, ids=("L1",))
    repo = tmp_path / "repo"
    (repo / "skills/x").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / "skills/x/SKILL.md").write_text("head\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "skills/x/SKILL.md").write_text("head\n" + APPLIED_QUOTE + "\n")
    _git(repo, "add", "-A")
    msg = "change\n\nLearning-Ids: L1"
    _git(repo, "commit", "-qm", msg)
    first = _git(repo, "rev-parse", "HEAD")
    (repo / "skills/y").mkdir()
    (repo / "skills/y/SKILL.md").write_text("other\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "second")
    tip = _git(repo, "rev-parse", "HEAD")
    pr_record = pr(merge_sha=tip, ids=["L1"])
    res = wb.writeback(lambda: [dict(pr_record)], ldir, repo=repo)
    assert res["applied"] == [] and res.get("returned") == ["L1"]  # without base: false negative
    ldir2 = tmp_path / "l2"
    ldir2.mkdir()
    make(ldir2, monkeypatch, ids=("L1",))
    res = wb.writeback(lambda: [dict(pr_record, base_sha=base)], ldir2, repo=repo)
    assert res["errors"] == [] and res["applied"] == ["L1"]


def test_a_failed_check_is_not_repeated_for_the_same_merge_sha(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",))
    calls = support.quotes_present(monkeypatch, wb, missing=(support.FILE,))
    listing = [pr(ids=["L1"])]
    assert wb.writeback(lambda: listing, tmp_path)["returned"] == ["L1"]
    assert len(calls) == 1
    res = wb.writeback(lambda: listing, tmp_path)
    assert len(calls) == 1 and "returned" not in res and res["applied"] == []
    assert rows(tmp_path)["L1"]["status"] == "captured"


def test_a_new_merge_sha_is_checked_again_after_a_failure(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",))
    calls = support.quotes_present(monkeypatch, wb, missing=(support.FILE,))
    wb.writeback(lambda: [pr(ids=["L1"])], tmp_path)
    wb.writeback(lambda: [pr(ids=["L1"], merge_sha="other999")], tmp_path)
    assert [call[2] for call in calls] == [SHA, "other999"]


@pytest.mark.parametrize("junk", ["{not json", '{"a": 1}', "[1, null]"])
def test_a_corrupt_failed_check_memo_means_re_check(tmp_path, monkeypatch, junk):
    make(tmp_path, monkeypatch, ids=("L1",))
    state = Path(config.state_dir())
    state.mkdir(parents=True, exist_ok=True)
    (state / config.FAILED_CHECKS_FILE).write_text(junk)
    calls = support.quotes_present(monkeypatch, wb, missing=(support.FILE,))
    res = wb.writeback(lambda: [pr(ids=["L1"])], tmp_path)
    assert len(calls) == 1 and res["returned"] == ["L1"]
