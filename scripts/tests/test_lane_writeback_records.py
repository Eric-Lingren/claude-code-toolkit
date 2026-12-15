"""lane_writeback reads change records only: no gh call, lane learnings records only, and a direct commit, a squash
merge and a merge PR all resolve through their record. The real-git tests build a tmp repo, run the real
write-change-records writer, then run write-back over the records it wrote.
"""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

import lane_wb_support as support

scripts_dir = Path(__file__).resolve().parent.parent
lane_dir = scripts_dir / "learnings-lane"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wb = _load(lane_dir / "lane_writeback.py", "lane_writeback_records")
config = _load(lane_dir / "config.py", "lane_config_records")
wcr = _load(scripts_dir / "attribution" / "write-change-records.py", "wcr_records")

UNIFIED = "unified-learnings.jsonl"
SKILL = "claude-code-shared/skills/x/SKILL.md"
QUOTE = support.QUOTE


def make(ldir, monkeypatch, ids=("L1",), **extra):
    monkeypatch.setenv("LOG_LEARNING_DEST", str(ldir))
    rows = [{"schema_version": "2", "id": learning_id, "timestamp": "2026-10-01T00:00:00Z", "type": "self",
             "reported_by": "t", "improves": "skill-x", "improves_type": "skill",
             "cause": "general_best_practice", "cause_label": None, "problem": "p",
             "why_missed": "w", "lesson": "l", "fix": "f",
             "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
             "confidence": "confirmed", "status": "applied", "applied_quote": QUOTE, **extra}
            for learning_id in ids]
    ldir.mkdir(exist_ok=True)
    (ldir / UNIFIED).write_text("".join(json.dumps(row) + "\n" for row in rows))


def rows(ldir):
    return {row["id"]: row for row in config.read_jsonl(ldir / UNIFIED)}


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    (path / "claude-code-shared/skills/x").mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@t")
    _git(path, "config", "user.name", "t")
    (path / SKILL).write_text("# Skill\n\n## Steps\n\nstep one\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", "base")
    return path


def _edit(repo, text):
    (repo / SKILL).write_text("# Skill\n\n## Steps\n\nstep one\n" + text + "\n")
    _git(repo, "add", "-A")


def _records(repo, tmp_path):
    out = tmp_path / "records"
    result = wcr.write_change_records(repo, out, ref="main", target_repo="o/r")
    assert not result["errors"], result
    return out


def _run(repo, tmp_path, ldir):
    return wb.writeback(learnings_dir=ldir, repo=repo, records_dir=_records(repo, tmp_path))


def test_direct_commit_with_trailer_and_record_verifies_the_row(repo, tmp_path, monkeypatch):
    ldir = tmp_path / "l"
    make(ldir, monkeypatch)
    _edit(repo, QUOTE)
    _git(repo, "commit", "-qm", "Apply learning\n\nLearning-Ids: L1")
    sha = _git(repo, "rev-parse", "HEAD")
    res = _run(repo, tmp_path, ldir)
    assert res == {"applied": ["L1"], "rejected": [], "errors": []}
    row = rows(ldir)["L1"]
    assert row["status"] == "applied" and row["merged_sha"] == sha and row["applied_quote"] == QUOTE


def test_squash_commit_resolves_through_its_record(repo, tmp_path, monkeypatch):
    ldir = tmp_path / "l"
    make(ldir, monkeypatch)
    _edit(repo, QUOTE)
    _git(repo, "commit", "-qm", "Apply learning (#12)\n\nLearning-Ids: L1")
    sha = _git(repo, "rev-parse", "HEAD")
    res = _run(repo, tmp_path, ldir)
    assert res["applied"] == ["L1"] and rows(ldir)["L1"]["merged_sha"] == sha


def test_merge_pr_resolves_through_its_record(repo, tmp_path, monkeypatch):
    ldir = tmp_path / "l"
    make(ldir, monkeypatch)
    _git(repo, "checkout", "-qb", "learnings-lane/skill-x")
    _edit(repo, QUOTE)
    _git(repo, "commit", "-qm", "Apply learning\n\nLearning-Ids: L1")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "--no-ff", "-qm", "Merge pull request #5 from o/learnings-lane/skill-x",
         "learnings-lane/skill-x")
    sha = _git(repo, "rev-parse", "HEAD")
    res = _run(repo, tmp_path, ldir)
    assert res["applied"] == ["L1"] and rows(ldir)["L1"]["merged_sha"] == sha


def test_record_without_the_quote_returns_the_row(repo, tmp_path, monkeypatch):
    ldir = tmp_path / "l"
    make(ldir, monkeypatch)
    _edit(repo, "something else entirely")
    _git(repo, "commit", "-qm", "Apply learning\n\nLearning-Ids: L1")
    res = _run(repo, tmp_path, ldir)
    assert res["applied"] == [] and res["returned"] == ["L1"]
    assert rows(ldir)["L1"]["status"] == "captured"


def test_manual_lane_record_is_not_used(repo, tmp_path, monkeypatch):
    ldir = tmp_path / "l"
    make(ldir, monkeypatch)
    _edit(repo, QUOTE)
    _git(repo, "commit", "-qm", "Plain change without trailer")
    before = (ldir / UNIFIED).read_text()
    res = _run(repo, tmp_path, ldir)
    assert res == {"applied": [], "rejected": [], "errors": []}
    assert (ldir / UNIFIED).read_text() == before


def test_writeback_makes_no_gh_call(repo, tmp_path, monkeypatch):
    ldir = tmp_path / "l"
    make(ldir, monkeypatch)
    _edit(repo, QUOTE)
    _git(repo, "commit", "-qm", "Apply learning\n\nLearning-Ids: L1")
    out = _records(repo, tmp_path)
    commands = []
    real_run = subprocess.run

    def spy(args, *a, **kw):
        commands.append(list(args))
        return real_run(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", spy)
    res = wb.writeback(learnings_dir=ldir, repo=repo, records_dir=out)
    assert res["applied"] == ["L1"]
    assert commands and not any(cmd[0] == "gh" for cmd in commands)


def test_module_has_no_gh_runner():
    assert not hasattr(wb, "gh_pr_state") and not hasattr(wb, "PrListing")


def test_load_changes_keeps_only_learnings_records_with_ids_and_pr(tmp_path):
    folder = tmp_path / "recs"
    folder.mkdir()

    def record(name, lane, refs, merged_at):
        (folder / f"{name}.json").write_text(json.dumps({
            "lane": lane, "source_refs": refs, "merged_sha": name * 3, "base_sha": "b" * 7,
            "touched_paths": ["p.md"], "merged_at": merged_at}))
    record("a", "learnings", ["pr:9", "branch:x", "L1", "L2"], "2026-10-02T00:00:00Z")
    record("b", "manual", ["pr:8"], "2026-10-01T00:00:00Z")
    record("c", "learnings", ["L3"], "2026-10-01T00:00:00Z")
    (folder / "bad.json").write_text("{not json")
    changes = wb.load_changes(folder)
    assert [change["merge_sha"] for change in changes] == ["ccc", "aaa"]
    assert changes[1]["ids"] == ["L1", "L2"] and changes[1]["number"] == 9 and changes[0]["number"] is None
    assert changes[1]["base_sha"] == "b" * 7 and changes[1]["touched_paths"] == ["p.md"]


def test_missing_records_dir_yields_no_changes(tmp_path):
    assert wb.load_changes(tmp_path / "nope") == []
