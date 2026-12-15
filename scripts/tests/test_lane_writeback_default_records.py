"""writeback(repo=...) with no records_dir reads <repo>/attribution/change-records, the folder the post-merge hook
uses. Real-git: build a tmp repo, write its change records into that default folder, run write-back."""
import importlib.util
import json
import subprocess
from pathlib import Path

import lane_wb_support as support

scripts_dir = Path(__file__).resolve().parent.parent
lane_dir = scripts_dir / "learnings-lane"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wb = _load(lane_dir / "lane_writeback.py", "lane_writeback_default_records")
config = _load(lane_dir / "config.py", "lane_config_default_records")
wcr = _load(scripts_dir / "attribution" / "write-change-records.py", "wcr_default_records")

SKILL = "claude-code-shared/skills/x/SKILL.md"
QUOTE = support.QUOTE


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def test_default_records_folder_under_repo_applies_the_row(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "claude-code-shared/skills/x").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    (repo / SKILL).write_text("# Skill\n\n## Steps\n\nstep one\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")

    ldir = tmp_path / "l"
    ldir.mkdir()
    monkeypatch.setenv("LOG_LEARNING_DEST", str(ldir))
    row = {"schema_version": "2", "id": "L1", "timestamp": "2026-10-01T00:00:00Z", "type": "self",
           "reported_by": "t", "improves": "skill-x", "improves_type": "skill",
           "cause": "general_best_practice", "cause_label": None, "problem": "p", "why_missed": "w",
           "lesson": "l", "fix": "f", "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
           "confidence": "confirmed", "status": "applied", "applied_quote": QUOTE}
    (ldir / "unified-learnings.jsonl").write_text(json.dumps(row) + "\n")

    (repo / SKILL).write_text("# Skill\n\n## Steps\n\nstep one\n" + QUOTE + "\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "Apply learning\n\nLearning-Ids: L1")
    sha = _git(repo, "rev-parse", "HEAD")

    folder = repo / "attribution" / "change-records"
    result = wcr.write_change_records(repo, folder, ref="main", target_repo="o/r")
    assert not result["errors"], result
    assert list(folder.glob("*.json"))

    res = wb.writeback(learnings_dir=ldir, repo=repo)
    assert res == {"applied": ["L1"], "rejected": [], "errors": []}
    got = {r["id"]: r for r in config.read_jsonl(ldir / "unified-learnings.jsonl")}["L1"]
    assert got["status"] == "applied" and got["merged_sha"] == sha
