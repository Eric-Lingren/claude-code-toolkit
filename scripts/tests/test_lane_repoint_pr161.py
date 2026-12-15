"""repoint_pr161: rows on the PR 161 squash sha move to the apply commit whose Learning-Ids trailer names them."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

LANE = Path(__file__).resolve().parents[1] / "learnings-lane"

SQUASH = "a" * 40
IDS = [f"{n}{n}{n}{n}{n}{n}{n}{n}-{n}{n}{n}{n}-4{n}{n}{n}-8{n}{n}{n}-{str(n) * 12}" for n in range(1, 8)]
# one list per apply commit; IDS[5] is named by the last commit but has no merged_sha, IDS[6] is named by none
NAMED = [IDS[0:2], IDS[2:3], IDS[3:4], [IDS[4], IDS[5]]]
ON_SQUASH = IDS[0:5]
ROW = {"type": "self", "reported_by": "to-tasks", "improves": "to-tasks", "improves_type": "skill",
       "cause": "general_best_practice", "cause_label": None, "problem": "p", "why_missed": "w", "lesson": "l",
       "fix": "f", "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}], "confidence": "confirmed",
       "schema_version": "2", "timestamp": "2026-06-06T07:11:55Z", "status": "applied"}


def load():
    spec = importlib.util.spec_from_file_location("repoint_pr161", LANE / "repoint_pr161.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


def init(path):
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "t@t")
    git(path, "config", "user.name", "t")
    git(path, "config", "tag.gpgSign", "false")
    git(path, "config", "commit.gpgSign", "false")


@pytest.fixture
def env(tmp_path, monkeypatch):
    """An origin whose apply commits are reachable only through refs/pull/161/head, and a repo that lacks them."""
    origin, repo = tmp_path / "origin", tmp_path / "repo"
    init(origin)
    git(origin, "commit", "-qm", "base", "--allow-empty")
    git(origin, "checkout", "-qb", "feature")
    shas = []
    for ids in NAMED:
        git(origin, "commit", "-q", "--allow-empty", "-m", f"apply learnings\n\nLearning-Ids: {','.join(ids)}")
        shas.append(git(origin, "rev-parse", "HEAD"))
    git(origin, "update-ref", "refs/pull/161/head", shas[-1])
    git(origin, "checkout", "-q", "main")
    git(origin, "branch", "-qD", "feature")
    init(repo)
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "fetch", "-q", "origin", "main")

    ldir = tmp_path / "learnings"
    ldir.mkdir()
    learnings = ldir / "unified-learnings.jsonl"
    rows = [{**ROW, "id": i, **({"merged_sha": SQUASH} if i in ON_SQUASH else {})} for i in IDS]
    learnings.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))

    mod = load()
    monkeypatch.setattr(mod, "SQUASH_SHA", SQUASH)
    monkeypatch.setattr(mod, "APPLY_COMMITS", tuple(s[:8] for s in shas))
    monkeypatch.setattr(mod, "EXPECTED_ROWS", len(ON_SQUASH))

    class Env:
        pass

    e = Env()
    e.mod, e.repo, e.origin, e.learnings, e.shas = mod, repo, origin, learnings, shas
    e.run = lambda *flags: mod.main([str(learnings), "--repo", str(repo), *flags])
    e.rows = lambda: {r["id"]: r for r in map(json.loads, learnings.read_text().splitlines())}
    e.tags = lambda: git(repo, "tag", "--list", "learnings-apply/*").split()
    return e


def test_dry_run_prints_mapping_and_changes_nothing(env, capsys):
    before = env.learnings.read_text()
    assert env.run() == 0
    out = capsys.readouterr().out
    for sha, ids in zip(env.shas, NAMED):
        for row_id in (i for i in ids if i in ON_SQUASH):
            assert f"{row_id} -> {sha}" in out
    assert IDS[5] not in out
    assert "dry run" in out
    assert env.learnings.read_text() == before
    assert env.tags() == []


def test_write_tags_apply_commits_and_repoints_rows(env, capsys):
    before = env.rows()
    assert env.run("--write") == 0
    out = capsys.readouterr().out
    assert env.tags() == sorted(f"learnings-apply/pr-161/{s[:8]}" for s in env.shas)
    for sha, ids in zip(env.shas, NAMED):
        assert git(env.repo, "rev-parse", f"learnings-apply/pr-161/{sha[:8]}^{{commit}}") == sha
        for row_id in (i for i in ids if i in ON_SQUASH):
            assert env.rows()[row_id] == {**before[row_id], "merged_sha": sha}
    assert env.rows()[IDS[5]] == before[IDS[5]] and env.rows()[IDS[6]] == before[IDS[6]]
    refs = " ".join(f"refs/tags/learnings-apply/pr-161/{s[:8]}" for s in env.shas)
    assert f"git -C {env.repo} push origin {refs}" in out
    assert git(env.origin, "tag", "--list") == ""


def test_second_write_changes_nothing(env, capsys):
    assert env.run("--write") == 0
    text, mtime = env.learnings.read_text(), env.learnings.stat().st_mtime_ns
    refs = git(env.repo, "show-ref", "--tags")
    capsys.readouterr()
    assert env.run("--write") == 0
    assert env.learnings.read_text() == text and env.learnings.stat().st_mtime_ns == mtime
    assert git(env.repo, "show-ref", "--tags") == refs
    assert "push origin" in capsys.readouterr().out


def assert_stops(env, capsys, message):
    before = env.learnings.read_text()
    for flags in ((), ("--write",)):
        assert env.run(*flags) == 1
        assert message in capsys.readouterr().err
    assert env.learnings.read_text() == before
    assert env.tags() == []


def set_rows(env, change):
    rows = list(env.rows().values())
    for row in rows:
        change(row)
    env.learnings.write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_missing_apply_commit_stops(env, capsys, monkeypatch):
    monkeypatch.setattr(env.mod, "APPLY_COMMITS", env.mod.APPLY_COMMITS[:3] + ("deadbeef",))
    assert_stops(env, capsys, "apply commit deadbeef not found")


@pytest.mark.parametrize("expected", [4, 6])
def test_row_count_mismatch_stops(env, capsys, monkeypatch, expected):
    monkeypatch.setattr(env.mod, "EXPECTED_ROWS", expected)
    assert_stops(env, capsys, f"expected {expected} rows, found 5")


def test_squash_row_named_by_no_trailer_stops(env, capsys):
    set_rows(env, lambda r: r.update(merged_sha=SQUASH) if r["id"] == IDS[6] else None)
    assert_stops(env, capsys, f"named by no apply commit: {IDS[6]}")


def test_row_named_by_two_commits_stops(env, capsys, monkeypatch):
    monkeypatch.setattr(env.mod, "APPLY_COMMITS", env.mod.APPLY_COMMITS + env.mod.APPLY_COMMITS[:1])
    assert_stops(env, capsys, "named by more than one apply commit")


def test_tag_on_another_commit_stops(env, capsys):
    name = f"learnings-apply/pr-161/{env.shas[3][:8]}"
    git(env.repo, "commit", "-qm", "other", "--allow-empty")
    git(env.repo, "tag", name)
    before = env.learnings.read_text()
    assert env.run("--write") == 1
    assert f"tag {name} already points elsewhere" in capsys.readouterr().err
    assert env.learnings.read_text() == before and env.tags() == [name]


def test_other_learnings_filename_stops(env, capsys):
    other = env.learnings.with_name("copy.jsonl")
    other.write_text(env.learnings.read_text())
    assert env.mod.main([str(other), "--repo", str(env.repo), "--write"]) == 1
    assert "must be named unified-learnings.jsonl" in capsys.readouterr().err
    assert env.tags() == []


def test_update_learning_failure_says_a_rerun_finishes(env, capsys, monkeypatch, tmp_path):
    real = env.mod.UPDATE
    # fails on the third apply commit, after the first two groups of rows have moved
    flaky = tmp_path / "flaky_update.py"
    flaky.write_text("import os, sys\n"
                     f"if {env.shas[2]!r} in sys.argv:\n    sys.exit(3)\n"
                     f"os.execv(sys.executable, [sys.executable, {str(real)!r}, *sys.argv[1:]])\n")
    monkeypatch.setattr(env.mod, "UPDATE", flaky)
    assert env.run("--write") == 1
    captured = capsys.readouterr()
    assert "ERROR: update-learning.py failed (exit 3)" in captured.err
    assert "re-run with --write to finish" in captured.err
    assert "push origin" not in captured.out
    assert env.rows()[IDS[0]]["merged_sha"] == env.shas[0] and env.rows()[IDS[3]]["merged_sha"] == SQUASH

    monkeypatch.setattr(env.mod, "UPDATE", real)
    assert env.run("--write") == 0
    assert [env.rows()[i]["merged_sha"] for i in ON_SQUASH] == [
        env.shas[0], env.shas[0], env.shas[1], env.shas[2], env.shas[3]]
    assert "push origin" in capsys.readouterr().out


def test_rerun_finishes_a_partly_written_file(env, capsys):
    set_rows(env, lambda r: r.update(merged_sha=env.shas[0]) if r["id"] in NAMED[0] else None)
    assert env.run("--write") == 0
    assert [env.rows()[i]["merged_sha"] for i in ON_SQUASH] == [
        env.shas[0], env.shas[0], env.shas[1], env.shas[2], env.shas[3]]
    assert len(env.tags()) == 4
