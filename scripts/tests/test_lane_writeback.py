import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import lane_wb_support as support

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wb = _load("lane_writeback")
config = _load("config")

SHA = "abc123def456"


def make(tmp_path, monkeypatch, ids=("L1", "L2", "L3")):
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    rows = [{"schema_version": "2", "id": learning_id, "timestamp": "2026-10-01T00:00:00Z", "type": "self",
             "reported_by": "t", "improves": "skill-x", "improves_type": "skill",
             "cause": "general_best_practice", "cause_label": None, "problem": "p",
             "why_missed": "w", "lesson": "l", "fix": "f", "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
             "confidence": "confirmed", "status": "captured", "applied_quote": support.QUOTE} for learning_id in ids]
    (tmp_path / "unified-learnings.jsonl").write_text("".join(json.dumps(learning_row) + "\n" for learning_row in rows))
    support.arm(monkeypatch, wb)


def rows(tmp_path):
    return {learning_row["id"]: learning_row for learning_row in config.read_jsonl(tmp_path / "unified-learnings.jsonl")}


def change(**kw):
    return support.change(ids=("L1", "L2", "L3"), sha=SHA, **kw)


def test_recorded_change_sets_applied_with_sha(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    res = wb.writeback(lambda: [change()], tmp_path)
    ledger_rows = rows(tmp_path)
    assert not res["errors"], res
    assert res["applied"] == ["L1", "L2", "L3"]
    assert all(ledger_rows[learning_id]["status"] == "applied" and ledger_rows[learning_id]["merged_sha"] == SHA for learning_id in ledger_rows)


def test_no_records_changes_nothing_and_rerun_idempotent(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    ledger_path = tmp_path / "unified-learnings.jsonl"
    before = ledger_path.read_text()
    assert wb.writeback(lambda: [], tmp_path)["applied"] == []
    assert ledger_path.read_text() == before
    wb.writeback(lambda: [change()], tmp_path)
    after = ledger_path.read_text()
    res = wb.writeback(lambda: [change()], tmp_path)
    assert res == {"applied": [], "rejected": [], "errors": []}
    assert ledger_path.read_text() == after


def test_unknown_ids_are_ignored(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    res = wb.writeback(lambda: [support.change(ids=("NOPE",), sha=SHA), support.change(ids=(), sha="other")], tmp_path)
    assert res == {"applied": [], "rejected": [], "errors": []}


# ---- escape_point from the merged commit diff ----
VEP = lane_dir.parent / "learning" / "validate-escape-point.py"
DOC = "# T\n\nintro\n\n## A\n\na1\n\n## B\n\nb1\n"
MSG = "change\n\nLearning-Ids: L1, L2"


def _git(repo, *git_args):
    return subprocess.run(["git", *git_args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def run_ep(tmp_path, monkeypatch, files, preset=None):
    ldir = tmp_path / "l"
    ldir.mkdir()
    make(ldir, monkeypatch)
    if preset:
        ledger_path = ldir / "unified-learnings.jsonl"
        recs = [json.loads(row) for row in ledger_path.read_text().splitlines()]
        recs[0]["escape_point"] = preset
        ledger_path.write_text("".join(json.dumps(record) + "\n" for record in recs))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    for name, text in {"skills/x/SKILL.md": DOC, "contracts/c.json": '{"a": 1}\n'}.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    for name, text in files.items():
        (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", MSG)
    sha = _git(repo, "rev-parse", "HEAD")
    change_record = support.change(ids=("L1", "L2"), sha=sha)
    res = wb.writeback(lambda: [change_record], ldir, repo=repo)
    assert not res["errors"], res
    return rows(ldir), repo


def test_one_section_stamped_on_all_members(tmp_path, monkeypatch):
    result, repo = run_ep(tmp_path, monkeypatch, {"skills/x/SKILL.md": DOC.replace("a1", "a2")})
    for learning_id in ("L1", "L2"):
        ep = result[learning_id]["escape_point"]
        assert ep["path"] == "skills/x/SKILL.md" and ep["section"].lstrip("# ") == "A"
        out = subprocess.run([sys.executable, str(VEP), "--root", str(repo)], input=json.dumps(ep),
                             capture_output=True, text=True).stdout
        assert json.loads(out) == ep
    assert "escape_point" not in result["L3"] and result["L3"]["status"] == "captured"


def test_two_sections_leave_null(tmp_path, monkeypatch):
    result, _ = run_ep(tmp_path, monkeypatch, {"skills/x/SKILL.md": DOC.replace("a1", "a2").replace("b1", "b2")})
    assert "escape_point" not in result["L1"] and "escape_point" not in result["L2"]


def test_json_file_leaves_null(tmp_path, monkeypatch):
    result, _ = run_ep(tmp_path, monkeypatch, {"contracts/c.json": '{"a": 2}\n'})
    assert "escape_point" not in result["L1"] and result["L1"]["status"] == "applied"


def test_existing_escape_point_kept(tmp_path, monkeypatch):
    keep = {"path": "other.md", "section": None}
    result, _ = run_ep(tmp_path, monkeypatch, {"skills/x/SKILL.md": DOC.replace("a1", "a2")}, preset=keep)
    assert result["L1"]["escape_point"] == keep
    assert result["L2"]["escape_point"]["path"] == "skills/x/SKILL.md"


def test_escape_walk_skipped_when_nothing_pending(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",))
    wb.writeback(lambda: [support.change(ids=("L1",), sha=SHA)], tmp_path)
    calls = []
    monkeypatch.setattr(wb, "commit_escape_point", lambda repo, sha: calls.append(sha))
    wb.writeback(lambda: [support.change(ids=("L1",), sha=SHA)], tmp_path, repo=tmp_path)
    assert calls == []


def test_update_learning_failure_recorded_and_skipped(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, ids=("L1",))

    class FakeUpdateResult:
        returncode = 2
        stderr = " boom \n"
    monkeypatch.setattr(wb, "_update", lambda args, env: FakeUpdateResult())
    res = wb.writeback(lambda: [support.change(ids=("L1",), sha=SHA)], tmp_path)
    assert res == {"applied": [], "rejected": [], "errors": ["L1: boom"]}
    assert rows(tmp_path)["L1"]["status"] == "captured"


def test_commit_escape_point_git_calls_are_timed_and_hang_returns_none(monkeypatch):
    seen = []

    def hang(repo, *args, **kw):
        seen.append(kw.get("timeout"))
        raise subprocess.TimeoutExpired(["git", *args], kw.get("timeout"))

    monkeypatch.setattr(wb.write_change_records, "git", hang)
    assert wb.commit_escape_point("/nonexistent", SHA) is None
    assert seen == [wb.GIT_TIMEOUT]


# ---- end to end: real hook, real record writer, real write-back, real update-learning.py ----
ROOT = Path(__file__).resolve().parents[3]
SHARED = ROOT / "claude-code-shared"
SKILL = "claude-code-shared/skills/x/SKILL.md"
E2E_QUOTE = "Always confirm the merged sha before reporting done."
FEATURE = "feat/skill-benchmark-trust"
GIT_ENV = {"GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "T",
           "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}


def _g(repo, *git_args):
    return subprocess.run(["git", *git_args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def _e2e_repo(tmp_path, monkeypatch):
    """Temp repo on main holding the real post-merge hook and a copy of the real scripts. The push step is stubbed
    (it would otherwise run against a real remote); LANE_STATE_DIR and LOG_LEARNING_DEST are temp dirs."""
    import shutil
    for key, val in GIT_ENV.items():
        monkeypatch.setenv(key, val)
    repo = tmp_path / "repo"
    repo.mkdir()
    _g(repo, "init", "-q", "-b", "main")
    (repo / ".githooks").mkdir()
    shutil.copy(ROOT / ".githooks" / "post-merge", repo / ".githooks" / "post-merge")
    shutil.copytree(SHARED / "scripts", repo / "claude-code-shared" / "scripts",
                    ignore=shutil.ignore_patterns("tests", "__pycache__"))
    shutil.copytree(SHARED / "contracts", repo / "claude-code-shared" / "contracts")
    (repo / "claude-code-shared/scripts/learning/learnings-push.py").write_text("")
    (repo / SKILL).parent.mkdir(parents=True, exist_ok=True)
    (repo / SKILL).write_text("# X\n\n## A\n\nbase text\n")
    _g(repo, "add", "-A")
    _g(repo, "commit", "-qm", "init")
    ldir = tmp_path / "ledger"
    ldir.mkdir()
    ledger_path = ldir / "unified-learnings.jsonl"
    row = {"schema_version": "2", "id": "L1", "timestamp": "2026-10-01T00:00:00Z", "type": "self",
           "reported_by": "t", "improves": "skill-x", "improves_type": "skill",
           "cause": "general_best_practice", "cause_label": None, "problem": "p",
           "why_missed": "w", "lesson": "l", "fix": "f", "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
           "confidence": "confirmed", "status": "applied", "applied_quote": E2E_QUOTE}
    ledger_path.write_text(json.dumps(row) + "\n")  # the interactive apply marks the row applied before any merge
    monkeypatch.setenv("LOG_LEARNING_DEST", str(ldir))
    monkeypatch.setenv("LANE_STATE_DIR", str(tmp_path / "state"))
    return repo, ldir


def _apply_commit(repo):
    _g(repo, "checkout", "-q", "-b", FEATURE)
    (repo / SKILL).write_text(f"# X\n\n## A\n\nbase text\n\n{E2E_QUOTE}\n")
    _g(repo, "add", "-A")
    _g(repo, "commit", "-qm", "apply learning\n\nLearning-Ids: L1")


def _run_hook(repo):
    import os
    subprocess.run(["bash", str(repo / ".githooks" / "post-merge")], cwd=repo, env=os.environ, check=True,
                   capture_output=True, text=True, timeout=60)


def _hook_job_log(repo):
    import time
    log = repo / ".git" / "change-records-job.log"
    end = time.monotonic() + 90
    while time.monotonic() < end:
        text = log.read_text() if log.exists() else ""
        if "regression queue finished" in text:
            return text
        time.sleep(0.2)
    raise AssertionError(text or "job never ran")


def _check_merged(repo, ldir, expect_sha):
    records = [json.loads(path.read_text()) for path in (repo / "attribution/change-records").glob("*.json")]
    learnings_records = [rec for rec in records if rec["lane"] == "learnings"]
    assert len(learnings_records) == 1 and "L1" in learnings_records[0]["source_refs"]
    assert learnings_records[0]["merged_sha"] == expect_sha
    row = rows(ldir)["L1"]
    assert row["status"] == "applied" and row["merged_sha"] == expect_sha


def test_merge_commit_to_main_writes_learnings_record_and_sets_merged_sha(tmp_path, monkeypatch):
    repo, ldir = _e2e_repo(tmp_path, monkeypatch)
    _apply_commit(repo)
    _g(repo, "checkout", "-q", "main")
    _g(repo, "merge", "--no-ff", "-q", "-m", "Merge pull request #5 from x/feat", FEATURE)
    merged = _g(repo, "rev-parse", "HEAD")
    assert len(_g(repo, "rev-list", "--parents", "-n1", "HEAD").split()) == 3  # a real merge commit
    _run_hook(repo)
    log = _hook_job_log(repo)
    assert "write-back finished with exit 0" in log, log
    _check_merged(repo, ldir, merged)


def test_squash_merge_to_main_sets_merged_sha_to_squash_commit(tmp_path, monkeypatch):
    repo, ldir = _e2e_repo(tmp_path, monkeypatch)
    _apply_commit(repo)
    feature_sha = _g(repo, "rev-parse", "HEAD")
    _g(repo, "checkout", "-q", "main")
    _g(repo, "merge", "--squash", "-q", FEATURE)
    _g(repo, "commit", "-qm", "apply learning (#6)\n\nLearning-Ids: L1")
    squashed = _g(repo, "rev-parse", "HEAD")
    assert squashed != feature_sha and len(_g(repo, "rev-list", "--parents", "-n1", "HEAD").split()) == 2
    _run_hook(repo)
    log = _hook_job_log(repo)
    assert "write-back finished with exit 0" in log, log
    _check_merged(repo, ldir, squashed)


def test_commit_on_feature_branch_is_not_picked_up_before_merge(tmp_path, monkeypatch):
    import os
    repo, ldir = _e2e_repo(tmp_path, monkeypatch)
    _apply_commit(repo)
    # The hook starts its job only on main, and the record writer scans main: nothing is written for the branch.
    _run_hook(repo)
    assert not (repo / ".git" / "change-records-job.log").exists()
    writer = repo / "claude-code-shared/scripts/attribution/write-change-records.py"
    out_dir = repo / "attribution" / "change-records"
    subprocess.run([sys.executable, str(writer), "--repo", str(repo), "--out-dir", str(out_dir)], check=True,
                   capture_output=True, text=True, env=os.environ)
    assert not list(out_dir.glob("*.json"))
    res = subprocess.run([sys.executable, str(lane_dir / "lane_writeback.py"), "--repo", str(repo), "--no-push"],
                         capture_output=True, text=True, env=os.environ)
    assert res.returncode == 0, res.stderr
    row = rows(ldir)["L1"]
    assert row["status"] == "applied" and "merged_sha" not in row
