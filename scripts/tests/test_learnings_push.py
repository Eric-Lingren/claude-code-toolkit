"""Tests for learning/learnings-push.py. Temp git repos + a bare 'remote' only."""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "learnings_push", Path(__file__).resolve().parents[1] / "learning" / "learnings-push.py")
lp = importlib.util.module_from_spec(_spec)
sys.modules["learnings_push"] = lp
_spec.loader.exec_module(lp)

REL = lp.LEARNINGS_REL
DIR = "claude-code-shared/learnings/"
EVENTS = DIR + "lane-events.jsonl"
ATTEMPTS = DIR + "lane-target-attempts.json"
GROUPS = DIR + "lesson-groups-filed.json"
FOUR = [REL, EVENTS, ATTEMPTS, GROUPS]


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                          check=True).stdout.strip()


def clone(bare, dest):
    git(dest.parent, "clone", "-q", str(bare), str(dest))
    git(dest, "config", "user.email", "t@example.com")
    git(dest, "config", "user.name", "T")
    git(dest, "checkout", "-q", "-B", "main")
    return dest


@pytest.fixture
def env(tmp_path):
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    git(seed, "config", "user.email", "t@example.com")
    git(seed, "config", "user.name", "T")
    (seed / REL).parent.mkdir(parents=True)
    (seed / REL).write_text('{"id":1}\n')
    (seed / EVENTS).write_text('{"event":"a"}\n')
    (seed / ATTEMPTS).write_text("{}\n")
    (seed / GROUPS).write_text("{}\n")
    (seed / "other.txt").write_text("x\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "init")
    git(seed, "remote", "add", "origin", str(bare))
    git(seed, "push", "-q", "origin", "main")
    work = clone(bare, tmp_path / "work")
    return {"bare": bare, "work": work, "tmp": tmp_path}


def test_staged_foreign_file_refuses_without_commit(env):
    work = env["work"]
    (work / REL).write_text('{"id":1}\n{"id":2}\n')
    (work / "other.txt").write_text("changed\n")
    git(work, "add", "other.txt")
    before = git(work, "rev-parse", "HEAD")
    assert lp.main(["--repo", str(work)]) == lp.EXIT_REFUSED
    assert git(work, "rev-parse", "HEAD") == before
    assert git(env["bare"], "rev-parse", "main") == before


def test_staged_new_file_refuses(env):
    work = env["work"]
    (work / "new.txt").write_text("n\n")
    git(work, "add", "new.txt")
    result = lp.push_learnings(work)
    assert result["status"] == "refused"
    assert "new.txt" in result["message"]


def test_unpushed_foreign_commit_refuses(env):
    work = env["work"]
    (work / "other.txt").write_text("local work\n")
    git(work, "commit", "-q", "-am", "wip")
    (work / REL).write_text('{"id":1}\n{"id":2}\n')
    before = git(work, "rev-parse", "HEAD")
    assert lp.push_learnings(work)["status"] == "refused"
    assert git(work, "rev-parse", "HEAD") == before
    assert git(env["bare"], "rev-parse", "main") != before


def test_not_on_main_refuses(env):
    work = env["work"]
    git(work, "checkout", "-q", "-b", "feature")
    (work / REL).write_text('{"id":1}\n{"id":2}\n')
    assert lp.main(["--repo", str(work)]) == lp.EXIT_REFUSED


def test_no_change_exits_zero_without_commit(env):
    work = env["work"]
    before = git(work, "rev-parse", "HEAD")
    assert lp.main(["--repo", str(work)]) == lp.EXIT_OK
    assert git(work, "rev-parse", "HEAD") == before
    assert lp.push_learnings(work)["status"] == "nothing"


def test_change_is_committed_and_pushed(env):
    work = env["work"]
    (work / REL).write_text('{"id":1}\n{"id":2}\n')
    (work / "other.txt").write_text("unstaged edit stays out\n")
    assert lp.main(["--repo", str(work)]) == lp.EXIT_OK
    assert git(env["bare"], "rev-parse", "main") == git(work, "rev-parse", "HEAD")
    assert git(work, "show", "--name-only", "--format=", "HEAD") == REL
    assert git(work, "status", "--porcelain") == "M other.txt"


def test_rejected_push_fetches_rebases_and_retries(env, monkeypatch):
    work = env["work"]
    # Another machine pushes first, so work's push is rejected as non-fast-forward.
    other = clone(env["bare"], env["tmp"] / "other")
    (other / "elsewhere.txt").write_text("e\n")
    git(other, "add", "elsewhere.txt")
    git(other, "commit", "-q", "-m", "other machine")
    git(other, "push", "-q", "origin", "main")
    other_head = git(other, "rev-parse", "HEAD")

    (work / REL).write_text('{"id":1}\n{"id":2}\n')
    calls = []
    real_git = lp._git

    def spy(repo, *args, timeout=60):
        calls.append(args[0])
        return real_git(repo, *args, timeout=timeout)

    monkeypatch.setattr(lp, "_git", spy)
    result = lp.push_learnings(work)
    assert result["status"] == "pushed", result
    assert calls.count("push") == 2  # rejected once, then retried
    after_first_push = calls[calls.index("push") + 1:]
    assert after_first_push.index("fetch") < after_first_push.index("rebase")
    assert "rebase" in after_first_push and "push" in after_first_push
    assert git(env["bare"], "rev-parse", "main") == git(work, "rev-parse", "HEAD")
    subprocess.run(["git", "merge-base", "--is-ancestor", other_head, "HEAD"], cwd=str(work),
                   check=True)
    assert git(work, "show", "--name-only", "--format=", "HEAD") == REL


def test_rebase_conflict_is_aborted_and_fails(env):
    work = env["work"]
    other = clone(env["bare"], env["tmp"] / "other")
    (other / REL).write_text('{"id":1}\n{"id":"theirs"}\n')
    git(other, "commit", "-q", "-am", "theirs")
    git(other, "push", "-q", "origin", "main")
    (work / REL).write_text('{"id":1}\n{"id":"ours"}\n')
    result = lp.push_learnings(work)
    assert result["status"] == "failed"
    assert git(work, "status", "--porcelain") == ""
    assert (work / REL).read_text() == '{"id":1}\n{"id":"ours"}\n'
    assert git(work, "rev-list", "--count", "origin/main..HEAD") == "1"


def test_concurrent_appends_union_merge_cleanly(env):
    work = env["work"]
    # Ship the repo's real .gitattributes to the remote, then re-sync work.
    attrs = Path(__file__).resolve().parents[3] / ".gitattributes"
    other = clone(env["bare"], env["tmp"] / "other")
    (other / ".gitattributes").write_text(attrs.read_text())
    git(other, "add", ".gitattributes")
    git(other, "commit", "-q", "-m", "attrs")
    git(other, "push", "-q", "origin", "main")
    git(work, "pull", "-q", "--ff-only", "origin", "main")
    (other / REL).write_text('{"id":1}\n{"id":"theirs"}\n')
    git(other, "commit", "-q", "-am", "theirs")
    git(other, "push", "-q", "origin", "main")
    (work / REL).write_text('{"id":1}\n{"id":"ours"}\n')
    result = lp.push_learnings(work)
    assert result["status"] == "pushed", result
    text = (work / REL).read_text()
    assert '"theirs"' in text and '"ours"' in text


def test_allowlist_is_defined_once_in_config_and_has_the_four_files_plus_regression_runs():
    assert list(lp.config.PUSH_ALLOWLIST) == FOUR + [DIR + "regression-runs.jsonl"]
    assert list(lp.ALLOWED_RELS) == FOUR + [DIR + "regression-runs.jsonl"]


@pytest.mark.parametrize("subset", [[EVENTS], [ATTEMPTS], [GROUPS], [REL, ATTEMPTS], FOUR])
def test_any_subset_of_allowlist_is_one_commit_and_pushed(env, subset):
    work = env["work"]
    before = git(work, "rev-parse", "HEAD")
    for rel in subset:
        (work / rel).write_text((work / rel).read_text() + '{"n":1}\n')
    (work / "other.txt").write_text("unstaged edit stays out\n")
    assert lp.main(["--repo", str(work)]) == lp.EXIT_OK
    assert git(work, "rev-list", "--count", f"{before}..HEAD") == "1"
    assert git(env["bare"], "rev-parse", "main") == git(work, "rev-parse", "HEAD")
    assert sorted(git(work, "show", "--name-only", "--format=", "HEAD").split("\n")) == sorted(subset)
    assert git(work, "status", "--porcelain") == "M other.txt"


def test_new_untracked_allowlisted_file_is_committed(env):
    work = env["work"]
    git(work, "rm", "-q", EVENTS)
    git(work, "commit", "-q", "-m", "drop events")
    git(work, "push", "-q", "origin", "main")
    (work / EVENTS).write_text('{"event":"b"}\n')
    assert lp.push_learnings(work)["status"] == "pushed"
    assert git(work, "show", "--name-only", "--format=", "HEAD") == EVENTS


def test_commit_message_lists_changed_files_capped_at_max_listed(env, monkeypatch):
    work = env["work"]
    (work / EVENTS).write_text('{"event":"c"}\n')
    (work / GROUPS).write_text('{"g":1}\n')
    assert lp.push_learnings(work)["status"] == "pushed"
    msg = git(work, "log", "-1", "--format=%B")
    assert "lane-events.jsonl" in msg and "lesson-groups-filed.json" in msg
    assert "unified-learnings.jsonl" not in msg
    monkeypatch.setattr(lp, "MAX_LISTED", 1)
    (work / EVENTS).write_text('{"event":"d"}\n')
    (work / GROUPS).write_text('{"g":2}\n')
    assert lp.push_learnings(work)["status"] == "pushed"
    msg = git(work, "log", "-1", "--format=%B")
    assert "+1 more" in msg


def test_staged_foreign_file_refuses_even_with_allowlisted_change(env):
    work = env["work"]
    (work / ATTEMPTS).write_text('{"t":1}\n')
    (work / "other.txt").write_text("changed\n")
    git(work, "add", "other.txt")
    before = git(work, "rev-parse", "HEAD")
    assert lp.main(["--repo", str(work)]) == lp.EXIT_REFUSED
    assert git(work, "rev-parse", "HEAD") == before


def test_unpushed_commit_on_allowlisted_files_only_is_pushed(env):
    work = env["work"]
    (work / EVENTS).write_text('{"event":"e"}\n')
    (work / ATTEMPTS).write_text('{"t":2}\n')
    git(work, "commit", "-q", "-am", "earlier lane state")
    assert lp.main(["--repo", str(work)]) == lp.EXIT_OK
    assert git(env["bare"], "rev-parse", "main") == git(work, "rev-parse", "HEAD")


def test_unpushed_commit_mixing_allowlisted_and_foreign_refuses(env):
    work = env["work"]
    (work / EVENTS).write_text('{"event":"f"}\n')
    (work / "other.txt").write_text("local work\n")
    git(work, "commit", "-q", "-am", "mixed")
    before = git(work, "rev-parse", "HEAD")
    assert lp.main(["--repo", str(work)]) == lp.EXIT_REFUSED
    assert git(env["bare"], "rev-parse", "main") != before


def test_no_change_to_any_allowlisted_file_exits_zero_without_commit(env):
    work = env["work"]
    (work / "other.txt").write_text("unrelated edit\n")
    before = git(work, "rev-parse", "HEAD")
    assert lp.main(["--repo", str(work)]) == lp.EXIT_OK
    assert git(work, "rev-parse", "HEAD") == before


def test_rejected_push_retry_works_with_state_file_change(env):
    work = env["work"]
    other = clone(env["bare"], env["tmp"] / "other")
    (other / "elsewhere.txt").write_text("e\n")
    git(other, "add", "elsewhere.txt")
    git(other, "commit", "-q", "-m", "other machine")
    git(other, "push", "-q", "origin", "main")
    (work / ATTEMPTS).write_text('{"t":3}\n')
    (work / EVENTS).write_text('{"event":"g"}\n')
    result = lp.push_learnings(work)
    assert result["status"] == "pushed", result
    assert git(env["bare"], "rev-parse", "main") == git(work, "rev-parse", "HEAD")
    assert sorted(git(work, "show", "--name-only", "--format=", "HEAD").split("\n")) == sorted([ATTEMPTS, EVENTS])


def test_rebase_step_status_failure_fails_closed_without_rebase(env, monkeypatch):
    work = env["work"]
    real_git = lp._git
    calls = []

    def fake(repo, *args, timeout=60):
        calls.append(args[0])
        if args[0] == "status":
            return subprocess.CompletedProcess(args, 124, "", "git status timed out")
        return real_git(repo, *args, timeout=timeout)

    monkeypatch.setattr(lp, "_git", fake)
    result = lp._rebase_onto_remote(work)
    assert result["status"] == "failed" and "git status failed" in result["message"]
    assert "rebase" not in calls


def _spy_git(monkeypatch):
    real_git = lp._git
    calls = []

    def spy(repo, *args, timeout=60):
        calls.append(args)
        return real_git(repo, *args, timeout=timeout)

    monkeypatch.setattr(lp, "_git", spy)
    return calls


def test_backlog_scan_is_one_git_call_regardless_of_commit_count(env, monkeypatch):
    work = env["work"]
    for i in range(4):
        (work / EVENTS).write_text('{"event":"%d"}\n' % i)
        git(work, "commit", "-q", "-am", f"lane {i}")
    calls = _spy_git(monkeypatch)
    assert lp.push_learnings(work)["status"] == "pushed"
    assert not any(c[0] == "diff-tree" for c in calls)
    assert not any(c[:2] == ("rev-list", "--parents") for c in calls)
    assert sum(1 for c in calls if c[0] == "log") == 1


def test_multi_commit_backlog_with_one_foreign_commit_names_only_that_commit(env):
    work = env["work"]
    (work / EVENTS).write_text('{"event":"first"}\n')
    git(work, "commit", "-q", "-am", "lane a")
    (work / "other.txt").write_text("local work\n")
    git(work, "commit", "-q", "-am", "foreign")
    foreign = git(work, "rev-parse", "HEAD")
    (work / ATTEMPTS).write_text('{"t":9}\n')
    git(work, "commit", "-q", "-am", "lane b")
    result = lp.push_learnings(work)
    assert result["status"] == "refused"
    assert "1 unpushed" in result["message"]
    assert foreign[: lp.SHORT_SHA_LEN] in result["message"]


def test_unpushed_merge_commit_refuses(env):
    work = env["work"]
    git(work, "checkout", "-q", "-b", "side")
    (work / EVENTS).write_text('{"event":"side"}\n')
    git(work, "commit", "-q", "-am", "side lane")
    git(work, "checkout", "-q", "main")
    (work / ATTEMPTS).write_text('{"t":5}\n')
    git(work, "commit", "-q", "-am", "main lane")
    git(work, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    merge = git(work, "rev-parse", "HEAD")
    result = lp.push_learnings(work)
    assert result["status"] == "refused"
    assert merge[: lp.SHORT_SHA_LEN] in result["message"]
    assert git(env["bare"], "rev-parse", "main") != merge


def test_unpushed_empty_commit_refuses(env):
    work = env["work"]
    git(work, "commit", "-q", "--allow-empty", "-m", "empty")
    assert lp.push_learnings(work)["status"] == "refused"


def test_unpushed_rename_out_of_allowlist_refuses(env):
    work = env["work"]
    git(work, "mv", GROUPS, "claude-code-shared/learnings/renamed-groups.json")
    git(work, "commit", "-q", "-m", "rename")
    assert lp.push_learnings(work)["status"] == "refused"


# --- backlog reporting ------------------------------------------------------

def _reject_pushes(bare):
    hook = Path(bare) / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho rejected >&2\nexit 1\n")
    hook.chmod(0o755)
    return hook


def _commit_lane_files(work, n):
    for i in range(n):
        (work / EVENTS).write_text('{"event":"%d"}\n' % i)
        git(work, "commit", "-q", "-am", f"lane {i}")


def test_backlog_is_zero_and_silent_after_a_successful_push(env):
    work = env["work"]
    _commit_lane_files(work, 3)
    result = lp.push_learnings(work)
    assert result["status"] == "pushed" and result["backlog"] == 0
    assert lp.backlog_warning(result["backlog"]) is None


def test_backlog_is_zero_when_nothing_to_push(env):
    result = lp.push_learnings(env["work"])
    assert result["status"] == "nothing" and result["backlog"] == 0
    assert lp.backlog_warning(result["backlog"]) is None


def test_backlog_counts_commits_left_when_push_keeps_failing(env):
    work = env["work"]
    _reject_pushes(env["bare"])
    _commit_lane_files(work, 3)
    (work / ATTEMPTS).write_text('{"t":1}\n')  # this tick's change becomes the 4th unpushed commit
    result = lp.push_learnings(work)
    assert result["status"] == "failed"
    assert result["backlog"] == 4


def test_backlog_grows_across_failing_ticks_and_clears_when_push_recovers(env):
    work = env["work"]
    hook = _reject_pushes(env["bare"])
    seen = []
    for i in range(3):
        (work / EVENTS).write_text('{"event":"tick%d"}\n' % i)
        seen.append(lp.push_learnings(work)["backlog"])
    assert seen == [1, 2, 3]
    hook.unlink()
    result = lp.push_learnings(work)
    assert result["status"] == "pushed" and result["backlog"] == 0


def test_backlog_on_foreign_commit_refusal_counts_all_unpushed(env):
    work = env["work"]
    _commit_lane_files(work, 2)
    (work / "other.txt").write_text("local work\n")
    git(work, "commit", "-q", "-am", "foreign")
    result = lp.push_learnings(work)
    assert result["status"] == "refused" and result["backlog"] == 3


def test_backlog_is_none_when_fetch_fails(env, monkeypatch):
    work = env["work"]
    real_git = lp._git

    def fake(repo, *args, timeout=60):
        if args[0] == "fetch":
            return subprocess.CompletedProcess(args, 1, "", "network down")
        return real_git(repo, *args, timeout=timeout)

    monkeypatch.setattr(lp, "_git", fake)
    result = lp.push_learnings(work)
    assert result["status"] == "failed" and result["backlog"] is None


def test_backlog_warning_flags_at_threshold_only():
    warn = lp.BACKLOG_WARN
    assert lp.backlog_warning(warn - 1) is None
    assert lp.backlog_warning(None) is None
    text = lp.backlog_warning(warn)
    assert text and str(warn) in text and "unpushed" in text
    assert lp.backlog_warning(3, threshold=3)
    assert lp.backlog_warning(2, threshold=3) is None


def test_backlog_threshold_comes_from_config():
    assert lp.BACKLOG_WARN == lp.config.PUSH_BACKLOG_WARN > 0


def test_cli_prints_backlog_warning_over_threshold(env, monkeypatch, capsys):
    work = env["work"]
    _reject_pushes(env["bare"])
    monkeypatch.setattr(lp, "BACKLOG_WARN", 2)
    _commit_lane_files(work, 2)
    assert lp.main(["--repo", str(work)]) == lp.EXIT_FAILED
    assert "warning: learnings push backlog: 2 unpushed" in capsys.readouterr().out


def test_git_log_failure_still_fails_closed_with_no_backlog_count(env, monkeypatch):
    work = env["work"]
    (work / REL).write_text('{"id":1}\n{"id":2}\n')
    real_git = lp._git

    def fake(repo, *args, timeout=60):
        if args[0] == "log":
            return subprocess.CompletedProcess(args, 128, "", "fatal: bad revision")
        return real_git(repo, *args, timeout=timeout)

    monkeypatch.setattr(lp, "_git", fake)
    before = git(work, "rev-parse", "HEAD")
    result = lp.push_learnings(work)
    assert result["status"] == "failed" and "log:" in result["message"]
    assert result["backlog"] is None
    assert git(work, "rev-parse", "HEAD") == before
    assert git(env["bare"], "rev-parse", "main") == before


@pytest.mark.parametrize("marker", ["MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD", "rebase-merge",
                                    "rebase-apply", "BISECT_LOG", "sequencer"])
def test_in_progress_git_operation_refuses_without_commit(env, marker):
    work = env["work"]
    (work / REL).write_text('{"id":1}\n{"id":2}\n')
    gitdir = work / ".git"
    if marker in ("rebase-merge", "rebase-apply", "sequencer"):
        (gitdir / marker).mkdir()
    else:
        (gitdir / marker).write_text("x\n")
    before = git(work, "rev-parse", "HEAD")
    result = lp.push_learnings(work)
    assert result["status"] == "refused" and marker in result["message"]
    assert lp.main(["--repo", str(work)]) == lp.EXIT_REFUSED
    assert git(work, "rev-parse", "HEAD") == before
    assert git(env["bare"], "rev-parse", "main") == before


def test_index_lock_refuses_without_commit(env):
    work = env["work"]
    (work / REL).write_text('{"id":1}\n{"id":2}\n')
    (work / ".git" / "index.lock").write_text("")
    before = git(work, "rev-parse", "HEAD")
    result = lp.push_learnings(work)
    assert result["status"] == "refused" and "index.lock" in result["message"]
    assert git(work, "rev-parse", "HEAD") == before


def test_marker_appearing_before_commit_refuses_without_commit(env, monkeypatch):
    work = env["work"]
    (work / REL).write_text('{"id":1}\n{"id":2}\n')
    real_git = lp._git

    def fake(repo, *args, timeout=60):
        res = real_git(repo, *args, timeout=timeout)
        if args[0] == "add":
            (work / ".git" / "MERGE_HEAD").write_text("x\n")
        return res

    monkeypatch.setattr(lp, "_git", fake)
    before = git(work, "rev-parse", "HEAD")
    result = lp.push_learnings(work)
    assert result["status"] == "refused" and "MERGE_HEAD" in result["message"]
    assert git(work, "rev-parse", "HEAD") == before
    assert git(work, "diff", "--cached", "--name-only") == ""


def test_marker_appearing_before_rebase_refuses_without_rebase(env, monkeypatch):
    work = env["work"]
    (work / REL).write_text('{"id":1}\n{"id":2}\n')
    real_git = lp._git
    calls = []

    def fake(repo, *args, timeout=60):
        calls.append(args[0])
        if args[0] == "push":
            (work / ".git" / "index.lock").write_text("")
            return subprocess.CompletedProcess(args, 1, "", "rejected")
        return real_git(repo, *args, timeout=timeout)

    monkeypatch.setattr(lp, "_git", fake)
    result = lp.push_learnings(work)
    assert result["status"] == "refused" and "index.lock" in result["message"]
    assert "rebase" not in calls
