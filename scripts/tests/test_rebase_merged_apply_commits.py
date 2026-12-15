"""A rebase-merged branch with several apply commits keeps one fix commit per apply commit.

Each commit has its own Learning-Ids trailer and its own edit. write-change-records.py must write one
record per rebased commit, and lane_writeback.py must give each commit's learnings that commit's sha
as merged_sha. Both run as CLIs against a tmp repo and a tmp learnings dir. No model or gh call.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

SHARED = Path(__file__).resolve().parents[2]
WRITER = SHARED / "scripts" / "attribution" / "write-change-records.py"
WRITEBACK = SHARED / "scripts" / "learnings-lane" / "lane_writeback.py"

SKILL_FILE = "claude-code-shared/skills/debug/SKILL.md"
BRANCH = "learnings/session"
# One entry per apply commit: (learning ids, section the commit edits, text it adds).
APPLIES = [
    (("L-101", "L-102"), "Reproduce", "Reproduce the failure twice before editing anything."),
    (("L-201",), "Fix", "Change one variable at a time while testing a hypothesis."),
    (("L-301", "L-302"), "Verify", "Run the whole related test file after the fix lands."),
]
ALL_IDS = [learning_id for ids, _, _ in APPLIES for learning_id in ids]


def git(repo, *args):
    env = dict(os.environ)
    env.update(
        GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.com",
        GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.com",
        GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
    )
    return subprocess.run(["git", *args], cwd=repo, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def commit_all(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def rebase_merged_repo(tmp_path):
    """Return (repo, branch shas, rebased shas on main), both lists in APPLIES order."""
    repo = tmp_path / "repo"
    skill = repo / SKILL_FILE
    skill.parent.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    skill.write_text("# Debug\n" + "".join(f"\n## {section}\n\nbase step\n" for _, section, _ in APPLIES))
    commit_all(repo, "initial")

    git(repo, "checkout", "-q", "-b", BRANCH)
    originals = []
    for ids, section, text in APPLIES:
        skill.write_text(skill.read_text().replace(
            f"## {section}\n\nbase step\n", f"## {section}\n\nbase step\n{text}\n"))
        originals.append(commit_all(repo, f"Apply {section} learnings\n\nLearning-Ids: {','.join(ids)}"))

    # main moves on, so the rebase really rewrites every branch commit.
    git(repo, "checkout", "-q", "main")
    (repo / "README.md").write_text("readme\n")
    commit_all(repo, "docs only")
    git(repo, "checkout", "-q", BRANCH)
    git(repo, "rebase", "-q", "main")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "--ff-only", "-q", BRANCH)
    rebased = git(repo, "rev-list", "--reverse", f"HEAD~{len(APPLIES)}..HEAD").split()
    return repo, originals, rebased


def seed_learnings(learnings_dir):
    """Applied rows with no merged_sha, each holding the text its own apply commit added."""
    rows = [{"schema_version": "2", "id": learning_id, "timestamp": "2026-10-01T00:00:00Z", "type": "self",
             "reported_by": "t", "improves": "debug", "improves_type": "skill",
             "cause": "general_best_practice", "cause_label": None, "problem": "p",
             "why_missed": "w", "lesson": "l", "fix": "f",
             "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
             "confidence": "confirmed", "status": "applied", "applied_quote": text}
            for ids, _, text in APPLIES for learning_id in ids]
    learnings_dir.mkdir()
    (learnings_dir / "unified-learnings.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))


def read_rows(learnings_dir):
    lines = (learnings_dir / "unified-learnings.jsonl").read_text().splitlines()
    return {row["id"]: row for row in map(json.loads, filter(None, lines))}


def run_script(script, env, *args):
    proc = subprocess.run([sys.executable, str(script), *args], env=env,
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


def test_each_rebased_apply_commit_gives_its_learnings_their_own_merged_sha(tmp_path):
    repo, originals, rebased = rebase_merged_repo(tmp_path)
    assert len(rebased) == len(APPLIES) >= 3
    assert not set(rebased) & set(originals)  # the rebase rewrote every commit
    assert git(repo, "rev-list", "--merges", "main") == ""

    records_dir = tmp_path / "records"
    learnings_dir = tmp_path / "learnings"
    seed_learnings(learnings_dir)
    env = dict(os.environ, LOG_LEARNING_DEST=str(learnings_dir), LANE_STATE_DIR=str(tmp_path / "state"))

    run_script(WRITER, env, "--repo", str(repo), "--out-dir", str(records_dir), "--target-repo", "o/r")

    records = {record["merged_sha"]: record
               for record in (json.loads(path.read_text()) for path in records_dir.glob("*.json"))}
    assert set(records) == set(rebased)  # one record per apply commit, none for "docs only"
    for sha, (ids, section, _) in zip(rebased, APPLIES):
        record = records[sha]
        assert record["lane"] == "learnings"
        assert record["source_refs"] == list(ids)  # only its own ids, and no pr: ref
        assert record["base_sha"] == git(repo, "rev-parse", f"{sha}^")
        assert record["sections"] == [{"path": SKILL_FILE, "section": f"## {section}"}]
        assert "ci_snapshot" not in record

    out = run_script(WRITEBACK, env, "--repo", str(repo), "--records-dir", str(records_dir), "--no-push")

    result = json.loads(out.splitlines()[0])
    assert sorted(result["applied"]) == sorted(ALL_IDS)
    assert result["errors"] == [] and "returned" not in result
    rows = read_rows(learnings_dir)
    for sha, (ids, _, _) in zip(rebased, APPLIES):
        for learning_id in ids:
            assert rows[learning_id]["status"] == "applied"
            assert rows[learning_id]["merged_sha"] == sha
            assert not rows[learning_id].get("pr_url")
    shas_per_commit = [{rows[learning_id]["merged_sha"] for learning_id in ids} for ids, _, _ in APPLIES]
    assert len(set().union(*shas_per_commit)) == len(APPLIES)  # no two commits share a merged_sha
