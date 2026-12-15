"""change-revert.sh on a squash change, then write-back: rows repointed to the squash's apply commits are marked.

Temp origin and clone only; gh is a fake on PATH. The revert PR is landed as a merge commit, which gives the revert's
change record the branch:revert/<change_id> ref that write-back matches on."""
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import lane_wb_support as support

SCRIPTS = Path(__file__).resolve().parent.parent


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wb = _load("lane_writeback_revert_chain", SCRIPTS / "learnings-lane" / "lane_writeback.py")
wcr = _load("write_change_records_revert_chain", SCRIPTS / "attribution" / "write-change-records.py")

APPLY_SHA = "1234abcd" + "0" * 32  # stands for an apply commit: reachable by tag only, never on main
SKILL = "claude-code-shared/skills/x/SKILL.md"


def test_change_revert_then_writeback_marks_repointed_rows(tmp_path, monkeypatch):
    for key, value in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                       "GIT_COMMITTER_EMAIL": "t@t", "GIT_CONFIG_GLOBAL": os.devnull,
                       "GIT_CONFIG_SYSTEM": os.devnull}.items():
        monkeypatch.setenv(key, value)
    origin, work = tmp_path / "origin.git", tmp_path / "work"

    def git(*args, repo=work):
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()

    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], capture_output=True, check=True)
    git("checkout", "-q", "-b", "main")
    skill = work / SKILL
    skill.parent.mkdir(parents=True)
    skill.write_text("# x\n")
    git("add", "-A")
    git("commit", "-qm", "initial")
    skill.write_text(f"# x\n{support.QUOTE}\n")
    git("commit", "-qam", "Apply learnings (#161)\n\nLearning-Ids: L1")
    squash = git("rev-parse", "HEAD")
    git("push", "-q", "-u", "origin", "main")
    records = work / "attribution" / "change-records"
    change_id = wcr.write_change_records(work, records, since=None, target_repo="o/r")["written"][-1]

    ldir = tmp_path / "learnings"
    ldir.mkdir()
    row = {"schema_version": "2", "id": "L1", "timestamp": "2026-10-01T00:00:00Z", "type": "self", "reported_by": "t",
           "improves": "x", "improves_type": "skill", "cause": "general_best_practice", "cause_label": None,
           "problem": "p", "why_missed": "w", "lesson": "l", "fix": "f",
           "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}], "confidence": "confirmed",
           "status": "applied", "merged_sha": APPLY_SHA}
    (ldir / "unified-learnings.jsonl").write_text(json.dumps(row) + "\n")

    gh = tmp_path / "bin" / "gh"
    gh.parent.mkdir()
    gh.write_text("#!/bin/sh\necho https://github.com/o/r/pull/162\n")
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{gh.parent}{os.pathsep}{os.environ['PATH']}",
           "CHANGE_REVERT_REPO": str(work), "CHANGE_REVERT_CHANGES_DIR": str(records)}
    proc = subprocess.run(["bash", str(SCRIPTS / "attribution" / "change-revert.sh"), change_id],
                          env=env, capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    git("merge", "-q", "--no-ff", f"revert/{change_id}", "-m", f"Merge pull request #162 from o/revert/{change_id}")
    wcr.write_change_records(work, records, since=None, target_repo="o/r")

    monkeypatch.setenv("LOG_LEARNING_DEST", str(ldir))
    monkeypatch.setitem(wb.config.SQUASH_APPLY_COMMITS, squash, (APPLY_SHA[:8],))
    res = wb.writeback(learnings_dir=ldir, repo=work, records_dir=records)
    assert not res["errors"], res
    assert res["reverted"] == ["L1"]
    got = json.loads((ldir / "unified-learnings.jsonl").read_text())
    assert (got["status"], got["reason"], got["merged_sha"]) == ("needs-human-review", "change reverted", APPLY_SHA)
