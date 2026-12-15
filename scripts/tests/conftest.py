"""Keep tests from reading or writing real per-machine files (the usage host-id, the capture
pending queue and the pr-revise watcher state dir, which config.py binds at import, so this must
run before collection) and from reaching the user's screen: without these stubs a test fires real
banners and drives real cmux. A test that exercises a binary sets its own stub, which wins over
these defaults."""
import os
import tempfile

import pytest

os.environ.setdefault(
    "CC_USAGE_HOST_FILE",
    os.path.join(tempfile.mkdtemp(prefix="cc-usage-host-"), "host-id"))
os.environ.setdefault("PR_REVISE_WATCHER_HOME", tempfile.mkdtemp(prefix="pr-revise-watcher-"))
for prefix in ("PR_REVISE_WATCHER", "REVIEW_WATCHER"):
    os.environ.setdefault(f"{prefix}_NOTIFY", "/usr/bin/true")
    os.environ.setdefault(f"{prefix}_ALERTER", "")
    os.environ.setdefault(f"{prefix}_CMUX", "/usr/bin/false")
# Watcher ticks are muted unless a queue view process is alive (view_restart.view_open). Tests
# run ticks with no view, so open the gate; the gate's own tests clear this.
os.environ.setdefault("WATCHER_SKIP_VIEW_GATE", "1")

# Git variables a hook, rebase --exec or worktree-aware shell exports. Inherited by a test's subprocess
# git calls they point every throwaway tmp repo at the outer repo (or a missing index), so whole files fail.
_GIT_REPO_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_PREFIX",
                 "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE")


@pytest.fixture(autouse=True)
def _no_outer_git_repo_env(monkeypatch):
    for name in _GIT_REPO_ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolated_state_env(monkeypatch, tmp_path):
    # Usage host-id file and lane failure capture queue (capture/pending.sh): per-test tmp dirs,
    # overriding any exported value so a test never reads or writes the real per-machine paths.
    monkeypatch.setenv("CC_USAGE_HOST_FILE", str(tmp_path / "cc-usage-host" / "host-id"))
    monkeypatch.setenv("IDEA_PENDING_DIR", str(tmp_path / "cc-idea-pending"))
    # Lane state (digest, status, locks): a kick in a test must never write the real ~/.local/state.
    monkeypatch.setenv("LANE_STATE_DIR", str(tmp_path / "lane-state-default"))


@pytest.fixture(autouse=True)
def spawned_benchmarks(monkeypatch):
    """Intercept the background benchmark (lane_benchmark.py commit) that /improve-skill-learnings apply starts: a test must
    never start a real model run. Returns the argv lists of every such spawn; every other Popen runs as normal."""
    import subprocess

    real_popen = subprocess.Popen
    spawned = []

    class Dummy:
        pid = 0

    def guarded(args, *a, **kw):
        if isinstance(args, (list, tuple)) and any(str(part).endswith("lane_benchmark.py") for part in args):
            spawned.append([str(part) for part in args])
            return Dummy()
        return real_popen(args, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", guarded)
    return spawned


@pytest.fixture
def stamp_repo(monkeypatch, tmp_path_factory):
    """Opt in (usefixtures) when a test runs the real log-learning.py without its own repo."""
    # Imported here: test_conftest_git_env.py runs a copy of this file alone, with no main_repo.py beside it.
    from main_repo import init_main_repo

    repo = init_main_repo(tmp_path_factory.mktemp("stamp-repo"))
    monkeypatch.setenv("LOG_LEARNING_DOTFILES_DIR", str(repo))
    return repo
