"""60-day backfill of change records over direct (first-parent) commits on main.

Runs the same write_change_records path the one-time backfill uses, with the default
`60 days ago` window, over a temp repo whose commit dates are relative to now.
"""
import importlib.util
from datetime import datetime, timedelta, timezone

import pytest

import test_write_change_records as base
from test_write_change_records import SCRIPT, git, squash_commit, write

spec = importlib.util.spec_from_file_location("write_change_records_backfill", SCRIPT)
wcr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wcr)

SKILL_FILE = "claude-code-shared/skills/debug/SKILL.md"
SCRIPT_FILE = "claude-code-shared/scripts/learning/log.py"


def days_ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    write(root, SKILL_FILE, base.SKILL_MD)
    write(root, SCRIPT_FILE, "print('v1')\n")
    write(root, "README.md", "readme\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "initial", date=days_ago(200))
    return root


def backfill(repo, out_dir):
    return wcr.write_change_records(repo, out_dir, since=wcr.DEFAULT_SINCE, ref="main")


def snapshot(out_dir):
    return {path.name: path.read_text() for path in sorted(out_dir.glob("*.json"))}


def test_window_default_is_60_days():
    assert wcr.DEFAULT_SINCE == "60 days ago"


def test_backfill_writes_records_only_for_commits_inside_the_window(repo, tmp_path):
    old = squash_commit(repo, {SCRIPT_FILE: "print('old')\n"}, "Old change", days_ago(90))
    inside = squash_commit(repo, {SKILL_FILE: base.SKILL_MD + "\nmore\n"},
                           "Recent skill change", days_ago(30))
    recent = squash_commit(repo, {SCRIPT_FILE: "print('new')\n"}, "Recent script change", days_ago(5))
    out = tmp_path / "changes"
    result = backfill(repo, out)
    written = set(base.records(out))
    assert written == {f"chg-{inside[:12]}.json", f"chg-{recent[:12]}.json"}
    assert f"chg-{old[:12]}.json" not in written
    assert len(result["written"]) == 2
    assert all(rec["lane"] == "manual" for rec in base.records(out).values())


def test_backfill_twice_writes_no_duplicates(repo, tmp_path):
    squash_commit(repo, {SKILL_FILE: base.SKILL_MD + "\nmore\n"}, "Skill change", days_ago(30))
    squash_commit(repo, {SCRIPT_FILE: "print('new')\n"}, "Script change", days_ago(5))
    out = tmp_path / "changes"
    first = backfill(repo, out)
    before = snapshot(out)
    second = backfill(repo, out)
    assert len(first["written"]) == 2
    assert second["written"] == []
    assert sorted(second["skipped"]) == sorted(first["written"])
    assert snapshot(out) == before
    assert list(out.glob("*.tmp")) == []


def test_backfill_gives_excluded_commits_no_record(repo, tmp_path):
    squash_commit(repo, {"claude-code-shared/learnings/unified-learnings.jsonl": '{"id": "L-2"}\n'},
                  "Add learning rows", days_ago(40))
    squash_commit(repo, {"claude-code-shared/scripts/tests/test_x.py": "pass\n"}, "Add a test", days_ago(35))
    squash_commit(repo, {"claude-code-shared/publish.json": "{}\n"}, "Edit config", days_ago(30))
    squash_commit(repo, {"claude-code-shared/resources/x.md": "# x\n"}, "Edit resources", days_ago(25))
    kept = squash_commit(repo, {SCRIPT_FILE: "print('real')\n"}, "Real script change", days_ago(20))
    out = tmp_path / "changes"
    result = backfill(repo, out)
    assert set(base.records(out)) == {f"chg-{kept[:12]}.json"}
    assert len(result["ignored"]) == 4
