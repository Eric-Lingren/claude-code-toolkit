"""backfill_fix_shas: merged_sha and applied_quote from a Learning-Ids trailer commit, in a temp git repo."""
import importlib.util
import json
import subprocess
from pathlib import Path

LANE = Path(__file__).resolve().parents[1] / "learnings-lane"
spec = importlib.util.spec_from_file_location("backfill_fix_shas", LANE / "backfill_fix_shas.py")
bf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bf)

SKILL_FILE = "claude-code-shared/skills/to-tasks/SKILL.md"
LONG = "Always copy requirements verbatim from the seed into each task description so nothing is lost."
ID_HIT, ID_MISS = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


ROW = {"type": "self", "reported_by": "to-tasks", "improves": "to-tasks", "improves_type": "skill",
       "cause": "general_best_practice", "cause_label": None, "problem": "p", "why_missed": "w", "lesson": "l",
       "fix": "f", "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}], "confidence": "confirmed",
       "schema_version": "2", "timestamp": "2026-06-06T07:11:55Z", "status": "applied"}


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def setup(tmp_path):
    repo = tmp_path / "repo"
    (repo / "claude-code-shared/skills/to-tasks").mkdir(parents=True)
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    (repo / SKILL_FILE).write_text("# T\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    (repo / SKILL_FILE).write_text(f"# T\nshort line\n{LONG}\n")
    git(repo, "commit", "-qam", f"edit skill\n\nLearning-Ids: {ID_HIT}")
    sha = git(repo, "rev-parse", "HEAD")
    ldir = tmp_path / "learnings"
    ldir.mkdir()
    rows = [{**ROW, "id": i} for i in (ID_HIT, ID_MISS)]
    f = ldir / "unified-learnings.jsonl"
    f.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return repo, f, sha


def test_dry_run_changes_nothing(tmp_path, capsys):
    repo, f, sha = setup(tmp_path)
    before = f.read_text()
    assert bf.main([str(f), "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "to-tasks: matched=1 unmatched=1" in out and "dry run" in out
    assert f.read_text() == before


def test_write_sets_merged_sha_and_quote_and_leaves_unmatched(tmp_path, capsys):
    repo, f, sha = setup(tmp_path)
    assert bf.main([str(f), "--repo", str(repo), "--write"]) == 0
    rows = {r["id"]: r for r in map(json.loads, f.read_text().splitlines())}
    assert rows[ID_HIT]["merged_sha"] == sha
    assert rows[ID_HIT]["applied_quote"] == LONG
    assert "merged_sha" not in rows[ID_MISS] and "applied_quote" not in rows[ID_MISS]
    assert "written=1" in capsys.readouterr().out


def test_unmatched_row_reported_and_untouched(tmp_path, capsys):
    repo, f, sha = setup(tmp_path)
    before = json.loads(f.read_text().splitlines()[1])
    bf.main([str(f), "--repo", str(repo), "--write"])
    assert json.loads(f.read_text().splitlines()[1]) == before
    assert "unmatched=1" in capsys.readouterr().out


def test_quote_cut_at_120(tmp_path):
    repo, f, sha = setup(tmp_path)
    (repo / SKILL_FILE).write_text("# T\n" + "x" * 300 + "\n")
    git(repo, "commit", "-qam", f"more\n\nLearning-Ids: {ID_MISS}")
    assert bf.backfill_row({"id": ID_MISS, "improves": "to-tasks"}, repo)["quote"] == "x" * 120


def test_id_outside_trailer_does_not_match(tmp_path):
    repo, f, sha = setup(tmp_path)
    (repo / SKILL_FILE).write_text("# T\nmore\n")
    git(repo, "commit", "-qam", f"mentions {ID_MISS} in prose only")
    assert bf.backfill_row({"id": ID_MISS, "improves": "to-tasks"}, repo)["source"] == "none"
