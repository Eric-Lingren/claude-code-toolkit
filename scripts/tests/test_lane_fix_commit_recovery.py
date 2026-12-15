"""fix_commit_recovery: temp git repo; no model called."""
import importlib.util
import os
import subprocess
from pathlib import Path

d = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("fix_commit_recovery_t", d / "fix_commit_recovery.py")
fr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fr)

SK = "claude-code-shared/skills/demo"


def git(repo, *a, date="2026-02-01T00:00:00"):
    env = dict(os.environ, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True, env=env).stdout.strip()


def commit(repo, text, date):
    f = repo / SK / "SKILL.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "c", date=date)
    return git(repo, "rev-parse", "HEAD")


def make(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "a@b.c")
    git(tmp_path, "config", "user.name", "t")
    c0 = commit(tmp_path, "intro\n", "2026-01-01T00:00:00")
    c1 = commit(tmp_path, "intro\nAlways validate the seed before any other work\n", "2026-03-01T00:00:00")
    return c0, c1


def test_applied_quote_finds_adding_commit_and_no_match_is_left_out(tmp_path):
    _, c1 = make(tmp_path)
    hit = fr.recover({"improves": "demo", "applied_quote": "validate the seed before any other work"}, tmp_path)
    assert hit == {"commit": c1, "source": "applied_quote"}
    miss = fr.recover({"improves": "demo", "applied_quote": "text never written", "fix": "nothing relevant here at all"}, tmp_path)
    assert miss == {"commit": None, "source": "none"}
    s = fr.summarize([{"improves": "demo", "applied_quote": "validate the seed"},
                      {"improves": "demo", "applied_quote": "zzz nope nope nope"}], tmp_path)
    assert s["demo"]["matched"] == 1 and s["demo"]["unmatched"] == 1


def test_fix_text_fallback_records_source(tmp_path):
    _, c1 = make(tmp_path)
    row = {"improves": "demo", "timestamp": "2026-02-01T00:00:00Z",
           "fix": "Add a pre-flight step. Always validate the seed before any other work"}
    assert fr.recover(row, tmp_path) == {"commit": c1, "source": "fix text"}


def test_fix_text_ignores_commits_before_the_learning(tmp_path):
    make(tmp_path)
    row = {"improves": "demo", "timestamp": "2026-06-01T00:00:00Z", "fix": "Always validate the seed before any other work"}
    assert fr.recover(row, tmp_path)["source"] == "none"
