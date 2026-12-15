"""pr-revise watcher run_worktree.prepare / _branch_worktree_at against a temp git repo.

gh and the `wt` worktree engine are stubbed with small shell scripts; nothing touches the real repo.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

WATCHER = Path(__file__).resolve().parents[1] / "pr-revise-watcher"
sys.path.insert(0, str(WATCHER))

import config  # noqa: E402
import run_worktree  # noqa: E402

REPO = "acme/widgets"
BRANCH = "feat"


def g(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          check=True, env=env).stdout.strip()


ENGINE = """#!/bin/sh
# stub `wt`: $1 = branch; prints the branch's worktree path (creating it from origin/<branch>)
[ -n "$STUB_ENGINE_FAIL" ] && exit 1
branch="$1"
existing=$(git worktree list --porcelain | awk -v b="refs/heads/$branch" '/^worktree /{p=$2} $0=="branch " b{print p}')
if [ -n "$existing" ]; then echo "$existing"; exit 0; fi
dir="$STUB_WT_ROOT/$branch"
git worktree add -q -B "$branch" "$dir" "origin/$branch" >/dev/null 2>&1 || exit 1
echo "$dir"
"""

GH = """#!/bin/sh
echo "$STUB_GH_JSON"
"""


@pytest.fixture
def env(tmp_path, monkeypatch):
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", "-q", str(origin), str(seed)], check=True, capture_output=True)
    (seed / "a").write_text("a")
    g(seed, "add", "a"); g(seed, "commit", "-qm", "a"); g(seed, "branch", "-M", "main")
    g(seed, "push", "-q", "origin", "main")
    g(seed, "checkout", "-qb", BRANCH)
    (seed / "b").write_text("b")
    g(seed, "add", "b"); g(seed, "commit", "-qm", "b")
    sha_a = g(seed, "rev-parse", "HEAD")
    g(seed, "push", "-q", "origin", BRANCH)
    (seed / "c").write_text("c")
    g(seed, "add", "c"); g(seed, "commit", "-qm", "c")
    sha_b = g(seed, "rev-parse", "HEAD")
    g(seed, "push", "-q", "origin", f"{sha_b}:refs/pull/1/head")
    checkout = tmp_path / "checkout"
    subprocess.run(["git", "clone", "-q", str(origin), str(checkout)], check=True, capture_output=True)

    engine = tmp_path / "wt"
    engine.write_text(ENGINE)
    engine.chmod(0o755)
    gh = tmp_path / "gh"
    gh.write_text(GH)
    gh.chmod(0o755)
    wt_root = tmp_path / "wts"
    wt_root.mkdir()
    monkeypatch.setattr(config, "WORKTREE_ENGINE", str(engine))
    monkeypatch.setattr(config, "policy_entry", lambda repo, policy_path=None: {"local_path": str(checkout)})
    monkeypatch.setenv("PR_REVISE_WATCHER_GH", str(gh))
    monkeypatch.setenv("STUB_WT_ROOT", str(wt_root))
    monkeypatch.setenv("STUB_GH_JSON", json.dumps({"headRefName": BRANCH, "isCrossRepository": False}))
    monkeypatch.delenv("STUB_ENGINE_FAIL", raising=False)
    rdir = tmp_path / "run"
    rdir.mkdir()
    return {"checkout": checkout, "rdir": str(rdir), "sha_a": sha_a, "sha_b": sha_b, "wt_root": wt_root}


def test_new_worktree_behind_pr_head_is_fast_forwarded(env):
    path, err = run_worktree.prepare(REPO, 1, env["rdir"])
    assert err is None
    assert path == str(env["wt_root"] / BRANCH)
    assert g(path, "rev-parse", "HEAD") == env["sha_b"]
    assert g(path, "rev-parse", "--abbrev-ref", "HEAD") == BRANCH


def test_existing_worktree_at_pr_head_is_reused(env):
    first, _ = run_worktree.prepare(REPO, 1, env["rdir"])
    again, err = run_worktree.prepare(REPO, 1, env["rdir"])
    assert err is None
    assert again == first
    assert g(again, "rev-parse", "HEAD") == env["sha_b"]
    assert not os.path.exists(os.path.join(env["rdir"], "wt"))


def test_existing_worktree_behind_is_never_moved_and_falls_back_to_detached(env):
    wt = env["wt_root"] / BRANCH
    g(env["checkout"], "worktree", "add", "-q", "-B", BRANCH, str(wt), f"origin/{BRANCH}")
    path, err = run_worktree.prepare(REPO, 1, env["rdir"])
    assert err is None
    assert path == os.path.join(env["rdir"], "wt")
    assert g(path, "rev-parse", "HEAD") == env["sha_b"]
    assert g(path, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"  # detached
    assert g(wt, "rev-parse", "HEAD") == env["sha_a"]  # untouched


def test_fork_pr_gets_detached_worktree(env, monkeypatch):
    monkeypatch.setenv("STUB_GH_JSON", json.dumps({"headRefName": BRANCH, "isCrossRepository": True}))
    path, err = run_worktree.prepare(REPO, 1, env["rdir"])
    assert err is None
    assert path == os.path.join(env["rdir"], "wt")
    assert g(path, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
    assert g(path, "rev-parse", "HEAD") == env["sha_b"]
    assert not (env["wt_root"] / BRANCH).exists()


def test_engine_failure_falls_back_to_detached(env, monkeypatch):
    monkeypatch.setenv("STUB_ENGINE_FAIL", "1")
    path, err = run_worktree.prepare(REPO, 1, env["rdir"])
    assert err is None
    assert path == os.path.join(env["rdir"], "wt")


def test_gh_garbage_output_falls_back_to_detached(env, monkeypatch):
    monkeypatch.setenv("STUB_GH_JSON", "not json")
    path, err = run_worktree.prepare(REPO, 1, env["rdir"])
    assert err is None
    assert path == os.path.join(env["rdir"], "wt")


def test_fetch_failure_returns_error(env):
    path, err = run_worktree.prepare(REPO, 99, env["rdir"])
    assert path is None
    assert err.startswith("git fetch failed")
    assert not os.path.exists(os.path.join(env["rdir"], "wt"))


def test_missing_checkout_returns_error(env, monkeypatch):
    monkeypatch.setattr(config, "policy_entry", lambda repo, policy_path=None: {})
    path, err = run_worktree.prepare(REPO, 1, env["rdir"])
    assert path is None
    assert err == f"no local checkout for {REPO}"


def test_remove_deletes_detached_worktree(env, monkeypatch):
    monkeypatch.setenv("STUB_ENGINE_FAIL", "1")
    path, _ = run_worktree.prepare(REPO, 1, env["rdir"])
    assert os.path.isdir(path)
    assert run_worktree.remove(REPO, env["rdir"]) is True
    assert not os.path.exists(path)
    assert run_worktree.remove(REPO, env["rdir"]) is False


def test_remove_leaves_branch_worktree_intact(env):
    path, err = run_worktree.prepare(REPO, 1, env["rdir"])
    assert err is None
    assert path == str(env["wt_root"] / BRANCH)
    assert run_worktree.remove(REPO, env["rdir"]) is False
    assert os.path.isdir(path)
    assert g(path, "rev-parse", "--abbrev-ref", "HEAD") == BRANCH
    assert str(path) in g(env["checkout"], "worktree", "list", "--porcelain")


def test_head_branch_timeout_returns_none(monkeypatch):
    import subprocess
    import run_worktree

    def boom(*a, **k):
        assert k["timeout"] == run_worktree.config.GH_TIMEOUT_SECONDS
        raise subprocess.TimeoutExpired(a[0], k["timeout"])
    monkeypatch.setattr(run_worktree.subprocess, "run", boom)
    assert run_worktree.head_branch("o/r", 1) is None


def test_git_timeout_returns_failed_result(monkeypatch):
    import subprocess
    import run_worktree

    def boom(*a, **k):
        assert k["timeout"] == run_worktree.fixes.GIT_TIMEOUT
        raise subprocess.TimeoutExpired(a[0], k["timeout"])
    monkeypatch.setattr(run_worktree.subprocess, "run", boom)
    res = run_worktree.git("/x", "fetch", "origin")
    assert res.returncode != 0 and "timed out" in res.stderr


@pytest.mark.parametrize("name", ["rm", "ls", "stop", "-h", "--help", "-x"])
def test_branch_wt_would_misread_gets_detached_worktree(env, monkeypatch, name):
    monkeypatch.setenv("STUB_GH_JSON", json.dumps({"headRefName": name, "isCrossRepository": False}))
    assert run_worktree.head_branch("o/r", 1) is None
    path, err = run_worktree.prepare(REPO, 1, env["rdir"])
    assert err is None
    assert path == os.path.join(env["rdir"], "wt")
    assert g(path, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"


def test_remove_failed_refs_only_touches_that_pr(tmp_path, monkeypatch):
    d = tmp_path / "co"
    d.mkdir()
    g(d, "init", "-q")
    g(d, "commit", "-q", "--allow-empty", "-m", "x")
    head = g(d, "rev-parse", "HEAD")
    g(d, "update-ref", "refs/pr-revise-failed/7/aaa", head)
    g(d, "update-ref", "refs/pr-revise-failed/7/bbb", head)
    g(d, "update-ref", "refs/pr-revise-failed/70/ccc", head)
    monkeypatch.setattr(run_worktree, "checkout_path", lambda repo: str(d))
    assert run_worktree.remove_failed_refs(REPO, 7) == 2
    assert g(d, "for-each-ref", "--format=%(refname)", "refs/pr-revise-failed/") == "refs/pr-revise-failed/70/ccc"
