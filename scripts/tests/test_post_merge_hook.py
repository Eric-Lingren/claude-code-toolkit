"""Tests for .githooks/post-merge: settings sync, linked-worktree skip, and the background change-record job.
Also .githooks/post-rewrite, which hands a rebase pull to post-merge."""
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
HOOK = ROOT / ".githooks" / "post-merge"
REWRITE_HOOK = ROOT / ".githooks" / "post-rewrite"
ENV = dict(
    os.environ,
    GIT_AUTHOR_NAME="T", GIT_AUTHOR_EMAIL="t@example.com",
    GIT_COMMITTER_NAME="T", GIT_COMMITTER_EMAIL="t@example.com",
    GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
)


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, env=ENV, check=True,
                          capture_output=True, text=True).stdout.rstrip()


def make_repo(tmp_path, job_body, push_body=None, writeback_body=None):
    """Temp repo with the real hook, a stub settings sync, and a stub record job.

    push_body, when given, is Python source for a stub claude-code-shared/scripts/learning/learnings-push.py.
    writeback_body, when given, is Python source for a stub claude-code-shared/scripts/learnings-lane/lane_writeback.py."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    hooks = repo / ".githooks"
    hooks.mkdir()
    for src in (HOOK, REWRITE_HOOK):
        shutil.copy(src, hooks / src.name)
        (hooks / src.name).chmod(0o755)
    prof = repo / "claude-code-shared" / "scripts" / "profile"
    prof.mkdir(parents=True)
    (prof / "sync-settings.py").write_text("")
    attribution = repo / "claude-code-shared" / "scripts" / "attribution"
    attribution.mkdir(parents=True)
    job = attribution / "commit-change-records.sh"
    job.write_text("#!/bin/bash\n" + job_body)
    job.chmod(0o755)
    if push_body is not None:
        learning = repo / "claude-code-shared" / "scripts" / "learning"
        learning.mkdir(parents=True)
        (learning / "learnings-push.py").write_text(push_body)
    if writeback_body is not None:
        lane = repo / "claude-code-shared" / "scripts" / "learnings-lane"
        lane.mkdir(parents=True)
        (lane / "lane_writeback.py").write_text(writeback_body)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    return repo


def run_hook(repo, timeout=15):
    start = time.monotonic()
    result = subprocess.run(["bash", str(repo / ".githooks" / "post-merge")], cwd=repo, env=ENV,
                       capture_output=True, text=True, timeout=timeout)
    return result, time.monotonic() - start


def wait_for(path, secs=5):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if path.exists():
            return True
        time.sleep(0.05)
    return False


def wait_for_log(repo, text):
    """Wait for a step's "finished" line in the job log. A marker file exists as soon as a step opens it, maybe
    before the step has written to it, so wait on this before reading a marker."""
    log = repo / ".git" / "change-records-job.log"
    return wait_until(lambda: log.exists() and text in log.read_text())


def assert_job_not_started(repo, marker):
    """Prove a negative: run the hook on main in the same repo as a positive control, poll until its
    job finishes, then check the marker holds exactly one run (the control's). A job the earlier
    hook started late would have queued first, run under the same lock, and left a second line."""
    log = repo / ".git" / "change-records-job.log"
    assert not log.exists()  # the hook under test queued nothing
    git(repo, "checkout", "-q", "main")
    result, _ = run_hook(repo)
    assert result.returncode == 0
    assert wait_until(lambda: log.exists() and "finished" in log.read_text())
    assert marker.read_text().split() == ["run"]


def test_main_starts_job_in_background(tmp_path):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path, f'echo "$CC_CHANGE_RECORDS_REPO" > {marker}\n')
    result, _ = run_hook(repo)
    assert result.returncode == 0
    assert wait_for_log(repo, "finished with exit")
    assert Path(marker.read_text().strip()).resolve() == repo.resolve()


def test_non_main_does_not_start_job(tmp_path):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path, f"echo run >> {marker}\n")
    git(repo, "checkout", "-q", "-b", "feature")
    result, _ = run_hook(repo)
    assert result.returncode == 0
    assert_job_not_started(repo, marker)


def test_detached_head_does_not_start_job(tmp_path):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path, f"echo run >> {marker}\n")
    git(repo, "checkout", "-q", "--detach")
    result, _ = run_hook(repo)
    assert result.returncode == 0
    assert_job_not_started(repo, marker)


def test_failing_job_still_exits_zero(tmp_path):
    repo = make_repo(tmp_path, "exit 7\n")
    result, _ = run_hook(repo)
    assert result.returncode == 0


def hold_job(release):
    # Blocks until the release file exists (capped at 120s so it can never leak).
    return f'for i in $(seq 1200); do [ -f {release} ] && break; sleep 0.1; done\n'


def test_slow_job_does_not_delay_hook(tmp_path):
    release = tmp_path / "release"
    repo = make_repo(tmp_path, hold_job(release))
    try:
        # Job blocks until released; hook returning at all (generous timeout) proves it does not wait.
        result, _ = run_hook(repo, timeout=60)
        assert result.returncode == 0
    finally:
        release.touch()


def test_slow_job_does_not_hold_stdout_pipe(tmp_path):
    # git captures hook output; a job inheriting the pipe would block the pull.
    release = tmp_path / "release"
    repo = make_repo(tmp_path, hold_job(release))
    try:
        # The pipe closing (cat exits) before release proves the job does not hold it.
        subprocess.run(f'bash {repo}/.githooks/post-merge | cat', shell=True, cwd=repo, env=ENV,
                       capture_output=True, timeout=60)
    finally:
        release.touch()


def wait_until(fn, secs=10):
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def test_job_output_goes_to_log_file(tmp_path):
    repo = make_repo(tmp_path, 'echo job-said-hello\necho job-oops >&2\n')
    result, _ = run_hook(repo)
    assert result.returncode == 0
    log = repo / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "job-oops" in log.read_text())
    assert "job-said-hello" in log.read_text()
    assert "job-said-hello" not in result.stdout + result.stderr


def test_concurrent_pulls_serialize_the_job(tmp_path):
    trace = tmp_path / "trace"
    repo = make_repo(tmp_path, f'echo start >> {trace}\nsleep 1\necho end >> {trace}\n')
    run_hook(repo)
    run_hook(repo)
    assert wait_until(lambda: trace.exists() and len(trace.read_text().split()) == 4, secs=15)
    assert trace.read_text().split() == ["start", "end", "start", "end"]


def test_lock_released_after_job(tmp_path):
    repo = make_repo(tmp_path, "true\n")
    run_hook(repo)
    log = repo / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "finished" in log.read_text())
    assert wait_until(lambda: not (repo / ".git" / "change-records-job.lock").exists())


def test_stale_lock_from_dead_pid_is_reclaimed(tmp_path):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path, f"touch {marker}\n")
    lock = repo / ".git" / "change-records-job.lock"
    lock.mkdir()
    dead = subprocess.Popen(["true"])
    dead.wait()
    (lock / "pid").write_text(str(dead.pid))
    run_hook(repo)
    assert wait_for(marker)


def test_exit_trap_leaves_lock_owned_by_another_pid(tmp_path):
    # The job rewrites the lock's pid to a live foreign pid (as if another job reclaimed it);
    # this job's exit must not delete that lock.
    repo = make_repo(tmp_path, 'echo $$ > "$CC_CHANGE_RECORDS_REPO/.git/change-records-job.lock/pid"\n')
    holder = subprocess.Popen(["sleep", "30"])
    try:
        job = repo / "claude-code-shared" / "scripts" / "attribution" / "commit-change-records.sh"
        job.write_text(f'#!/bin/bash\necho {holder.pid} > "$CC_CHANGE_RECORDS_REPO/.git/change-records-job.lock/pid"\n')
        run_hook(repo)
        log = repo / ".git" / "change-records-job.log"
        assert wait_until(lambda: log.exists() and "finished" in log.read_text())
        time.sleep(0.5)
        lock = repo / ".git" / "change-records-job.lock"
        assert lock.exists() and (lock / "pid").read_text().strip() == str(holder.pid)
    finally:
        holder.kill()


def test_live_lock_makes_job_wait_then_give_up(tmp_path):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path, f"touch {marker}\n")
    lock = repo / ".git" / "change-records-job.lock"
    lock.mkdir()
    holder = subprocess.Popen(["sleep", "30"])
    try:
        (lock / "pid").write_text(str(holder.pid))
        env = dict(ENV, CC_CHANGE_RECORDS_LOCK_WAIT="1")
        subprocess.run(["bash", str(repo / ".githooks" / "post-merge")], cwd=repo, env=env,
                       capture_output=True, timeout=15)
        log = repo / ".git" / "change-records-job.log"
        assert wait_until(lambda: log.exists() and "lock" in log.read_text() and "skipped" in log.read_text())
        assert not marker.exists()
        assert lock.exists()  # a live holder's lock is never stolen
    finally:
        holder.kill()


def test_index_lock_present_skips_cleanly(tmp_path):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path, f"touch {marker}\n")
    (repo / ".git" / "index.lock").write_text("")
    env = dict(ENV, CC_CHANGE_RECORDS_INDEX_WAIT="1")
    result = subprocess.run(["bash", str(repo / ".githooks" / "post-merge")], cwd=repo, env=env,
                       capture_output=True, text=True, timeout=15)
    assert result.returncode == 0
    log = repo / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "index.lock" in log.read_text())
    assert not marker.exists()
    assert wait_until(lambda: not (repo / ".git" / "change-records-job.lock").exists())


def test_linked_worktree_skips_everything(tmp_path):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path, f"echo run >> {marker}\n")
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "other", str(wt))
    result, _ = run_hook(wt)
    assert result.returncode == 0
    assert_job_not_started(repo, marker)


def test_job_path_points_at_an_executable_file_in_the_repo():
    """A missed rename would make the hook's `[ -x "$JOB" ]` guard skip record-writing silently."""
    import re
    match = re.search(r'^\s*JOB="\$REPO/([^"]+)"', HOOK.read_text(), re.M)
    assert match, "no JOB= line found in post-merge"
    job = ROOT / match.group(1)
    assert job.is_file(), job
    assert os.access(job, os.X_OK), job


def push_stub(marker):
    return f"import sys\nopen({str(marker)!r}, 'a').write(' '.join(['push'] + sys.argv[1:]) + '\\n')\n"


def test_main_runs_learnings_push_with_repo(tmp_path):
    marker = tmp_path / "pushed"
    repo = make_repo(tmp_path, "true\n", push_stub(marker))
    result, _ = run_hook(repo)
    assert result.returncode == 0
    assert wait_for_log(repo, "learnings push finished")
    argv = marker.read_text().split()
    assert argv[:2] == ["push", "--repo"]
    assert Path(argv[2]).resolve() == repo.resolve()


def test_learnings_push_runs_after_change_records_job(tmp_path):
    trace = tmp_path / "trace"
    repo = make_repo(tmp_path, f'echo records >> {trace}\nsleep 1\n', push_stub(trace))
    run_hook(repo)
    assert wait_until(lambda: trace.exists() and len(trace.read_text().split("\n")) > 2, secs=15)
    assert [ln.split()[0] for ln in trace.read_text().splitlines()] == ["records", "push"]


def test_learnings_push_serialized_by_the_job_lock(tmp_path):
    trace = tmp_path / "trace"
    stub = (f"import time\nopen({str(trace)!r}, 'a').write('start\\n')\ntime.sleep(1)\n"
            f"open({str(trace)!r}, 'a').write('end\\n')\n")
    repo = make_repo(tmp_path, "true\n", stub)
    run_hook(repo)
    run_hook(repo)
    assert wait_until(lambda: trace.exists() and len(trace.read_text().split()) == 4, secs=20)
    assert trace.read_text().split() == ["start", "end", "start", "end"]


def test_slow_learnings_push_does_not_delay_hook(tmp_path):
    release = tmp_path / "release"
    stub = ("import os, time\n"
            f"for _ in range(1200):\n    if os.path.exists({str(release)!r}): break\n    time.sleep(0.1)\n")
    repo = make_repo(tmp_path, "true\n", stub)
    try:
        result, _ = run_hook(repo, timeout=60)
        assert result.returncode == 0
    finally:
        release.touch()


def test_failing_learnings_push_still_exits_zero_and_is_logged(tmp_path):
    repo = make_repo(tmp_path, "true\n", "import sys\nprint('push-oops', file=sys.stderr)\nsys.exit(7)\n")
    result, _ = run_hook(repo)
    assert result.returncode == 0
    log = repo / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "learnings push finished with exit 7" in log.read_text())
    assert "push-oops" in log.read_text()


def test_non_main_does_not_run_learnings_push(tmp_path):
    marker = tmp_path / "pushed"
    repo = make_repo(tmp_path, "true\n", push_stub(marker))
    git(repo, "checkout", "-q", "-b", "feature")
    result, _ = run_hook(repo)
    assert result.returncode == 0
    git(repo, "checkout", "-q", "main")  # positive control: main runs it once
    run_hook(repo)
    assert wait_for_log(repo, "learnings push finished")
    assert len(marker.read_text().splitlines()) == 1


def test_linked_worktree_does_not_run_learnings_push(tmp_path):
    marker = tmp_path / "pushed"
    repo = make_repo(tmp_path, "true\n", push_stub(marker))
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "other", str(wt))
    result, _ = run_hook(wt)
    assert result.returncode == 0
    assert not (repo / ".git" / "change-records-job.log").exists()
    run_hook(repo)  # positive control: main runs it once, so a late job from the worktree would show as a second line
    assert wait_for_log(repo, "learnings push finished")
    assert len(marker.read_text().splitlines()) == 1


def test_missing_learnings_push_is_skipped_quietly(tmp_path):
    repo = make_repo(tmp_path, "true\n")
    result, _ = run_hook(repo)
    assert result.returncode == 0
    log = repo / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "finished" in log.read_text())


def test_push_path_points_at_a_real_file_in_the_repo():
    """A missed rename would make the hook's `[ -f "$PUSH" ]` guard skip the learnings push silently."""
    import re
    match = re.search(r'^\s*PUSH="\$REPO/([^"]+)"', HOOK.read_text(), re.M)
    assert match, "no PUSH= line found in post-merge"
    assert (ROOT / match.group(1)).is_file()


def writeback_stub(marker, exit_code=0, message=None):
    msg = f"print({message!r}, file=sys.stderr)\n" if message else ""
    return (f"import sys\nopen({str(marker)!r}, 'a').write(' '.join(['writeback'] + sys.argv[1:]) + '\\n')\n"
            f"{msg}sys.exit({exit_code})\n")


def test_job_order_is_records_then_writeback_no_push_then_one_push(tmp_path):
    trace = tmp_path / "trace"
    repo = make_repo(tmp_path, f"echo records >> {trace}\nsleep 1\n", push_stub(trace),
                     writeback_stub(trace))
    result, _ = run_hook(repo)
    assert result.returncode == 0
    assert wait_until(lambda: trace.exists() and len(trace.read_text().splitlines()) >= 3, secs=15)
    assert wait_until(lambda: "learnings push finished" in (repo / ".git" / "change-records-job.log").read_text())
    lines = trace.read_text().splitlines()
    assert [ln.split()[0] for ln in lines] == ["records", "writeback", "push"]
    wb = lines[1].split()
    assert wb[:2] == ["writeback", "--repo"] and wb[-1] == "--no-push"
    assert Path(wb[2]).resolve() == repo.resolve()
    assert lines[2].split()[:2] == ["push", "--repo"]


def test_failing_writeback_exits_zero_is_logged_and_push_still_runs(tmp_path):
    trace = tmp_path / "trace"
    repo = make_repo(tmp_path, "true\n", push_stub(trace),
                     writeback_stub(trace, exit_code=3, message="wb-oops"))
    result, _ = run_hook(repo)
    assert result.returncode == 0
    log = repo / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "learnings push finished" in log.read_text())
    text = log.read_text()
    assert "wb-oops" in text
    assert "write-back finished with exit 3" in text
    assert [ln.split()[0] for ln in trace.read_text().splitlines()] == ["writeback", "push"]


def test_crashing_writeback_is_logged_not_fatal(tmp_path):
    repo = make_repo(tmp_path, "true\n", "import sys\n", "raise RuntimeError('wb-crash')\n")
    result, _ = run_hook(repo)
    assert result.returncode == 0
    log = repo / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "learnings push finished" in log.read_text())
    assert "wb-crash" in log.read_text()


def test_writeback_serialized_by_the_job_lock(tmp_path):
    trace = tmp_path / "trace"
    stub = (f"import time\nopen({str(trace)!r}, 'a').write('start\\n')\ntime.sleep(1)\n"
            f"open({str(trace)!r}, 'a').write('end\\n')\n")
    repo = make_repo(tmp_path, "true\n", writeback_body=stub)
    run_hook(repo)
    run_hook(repo)
    assert wait_until(lambda: trace.exists() and len(trace.read_text().split()) == 4, secs=20)
    assert trace.read_text().split() == ["start", "end", "start", "end"]


def test_non_main_and_linked_worktree_do_not_run_writeback(tmp_path):
    marker = tmp_path / "wb"
    repo = make_repo(tmp_path, "true\n", writeback_body=writeback_stub(marker))
    git(repo, "checkout", "-q", "-b", "feature")
    result, _ = run_hook(repo)
    assert result.returncode == 0
    git(repo, "checkout", "-q", "main")
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "other", str(wt))
    result, _ = run_hook(wt)
    assert result.returncode == 0
    assert not (repo / ".git" / "change-records-job.log").exists()
    run_hook(repo)  # positive control: main runs it exactly once
    assert wait_for_log(repo, "write-back finished")
    assert len(marker.read_text().splitlines()) == 1


def test_missing_writeback_is_skipped_quietly_and_push_runs(tmp_path):
    marker = tmp_path / "pushed"
    repo = make_repo(tmp_path, "true\n", push_stub(marker))
    result, _ = run_hook(repo)
    assert result.returncode == 0
    assert wait_for(marker)


def test_writeback_path_points_at_a_real_file_in_the_repo():
    """A missed rename would make the hook's `[ -f "$WRITEBACK" ]` guard skip write-back silently."""
    import re
    match = re.search(r'^\s*WRITEBACK="\$REPO/([^"]+)"', HOOK.read_text(), re.M)
    assert match, "no WRITEBACK= line found in post-merge"
    assert (ROOT / match.group(1)).is_file()


def test_hook_asks_writeback_not_to_push():
    """The one push is the hook's own learnings_push call; write-back must never push by itself."""
    assert '"$WRITEBACK" --repo "$REPO" --no-push' in HOOK.read_text().replace("python3 ", "")


def test_job_appends_the_metrics_line_to_the_digest_in_the_home_state_dir(tmp_path):
    """Real lane_status.py in the temp repo, HOME and the state-dir env isolated: the hook's call lands one metrics
    line in ~/.local/state/learnings/digest.log, between write-back and the push in the job log."""
    scripts = ROOT / "claude-code-shared" / "scripts"
    repo = make_repo(tmp_path, "true\n", "import sys\n", "import sys\n")
    lane = repo / "claude-code-shared" / "scripts" / "learnings-lane"
    for name in ("lane_status", "config", "tick_record", "lane_loader", "exit_bar", "lane_benchmark", "procgroup"):
        shutil.copy(scripts / "learnings-lane" / f"{name}.py", lane / f"{name}.py")
    shared = repo / "claude-code-shared" / "scripts" / "shared"
    shared.mkdir(parents=True)
    shutil.copy(scripts / "shared" / "change_records_path.py", shared / "change_records_path.py")
    shutil.copy(scripts / "shared" / "learning_counts.py", shared / "learning_counts.py")
    learnings = repo / "claude-code-shared" / "learnings"
    learnings.mkdir(parents=True)
    (learnings / "unified-learnings.jsonl").write_text(
        '{"id": "l1", "status": "applied", "improves": "grill-me"}\n'
        '{"id": "l2", "status": "captured", "improves": "grill-me"}\n')
    skill = repo / "claude-code-shared" / "skills" / "grill-me"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("one two three")
    home = tmp_path / "home"
    home.mkdir()
    env = {env_key: env_value for env_key, env_value in ENV.items() if env_key not in ("LANE_STATE_DIR", "LEARNINGS_LANE_HOME", "LOG_LEARNING_DEST")}
    env["HOME"] = str(home)
    result = subprocess.run(["bash", str(repo / ".githooks" / "post-merge")], cwd=repo, env=env, capture_output=True,
                       text=True, timeout=15)
    assert result.returncode == 0
    log = repo / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "learnings push finished" in log.read_text())
    text = log.read_text()
    assert (text.index("write-back finished") < text.index("metrics line finished with exit 0")
            < text.index("learnings push finished"))
    digest = home / ".local" / "state" / "learnings" / "digest.log"
    lines = [ln for ln in digest.read_text().splitlines() if " metrics: " in ln]
    assert len(lines) == 1
    assert lines[0].endswith("metrics: applied 1, verified 0, recurred 0")


def test_failing_metrics_line_is_logged_and_the_push_still_runs(tmp_path):
    marker = tmp_path / "pushed"
    repo = make_repo(tmp_path, "true\n", push_stub(marker), "import sys\n")
    lane = repo / "claude-code-shared" / "scripts" / "learnings-lane"
    (lane / "lane_status.py").write_text("raise RuntimeError('metrics-crash')\n")
    result, _ = run_hook(repo)
    assert result.returncode == 0
    log = repo / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "learnings push finished" in log.read_text())
    assert "metrics-crash" in log.read_text() and "metrics line finished with exit 1" in log.read_text()
    assert wait_for(marker)


def test_metrics_path_points_at_a_real_file_in_the_repo():
    import re
    match = re.search(r'^\s*METRICS="\$REPO/([^"]+)"', HOOK.read_text(), re.M)
    assert match, "no METRICS= line found in post-merge"
    assert (ROOT / match.group(1)).is_file()
    assert '"$METRICS" --metrics-line --repo "$REPO"' in HOOK.read_text().replace("python3 ", "")


# --- post-rewrite: a rebase pull still runs the job ------------------------------------------------------------------

def run_rewrite_hook(repo, kind):
    return subprocess.run(["bash", str(repo / ".githooks" / "post-rewrite"), kind], cwd=repo, env=ENV,
                          input="", capture_output=True, text=True, timeout=15)


def test_post_rewrite_rebase_on_main_starts_job(tmp_path):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path, f"echo run >> {marker}\n")
    result = run_rewrite_hook(repo, "rebase")
    assert result.returncode == 0
    assert wait_for_log(repo, "finished with exit")
    assert marker.read_text().split() == ["run"]


def test_post_rewrite_amend_does_not_start_job(tmp_path):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path, f"echo run >> {marker}\n")
    result = run_rewrite_hook(repo, "amend")
    assert result.returncode == 0
    assert_job_not_started(repo, marker)


def test_job_waits_for_rebase_to_finish(tmp_path):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path, f"touch {marker}\n")
    rebase_dir = repo / ".git" / "rebase-merge"
    rebase_dir.mkdir()
    result = run_rewrite_hook(repo, "rebase")
    assert result.returncode == 0
    time.sleep(1.5)
    assert not marker.exists()
    rebase_dir.rmdir()
    assert wait_for(marker)


def test_rebase_in_progress_past_wait_skips_cleanly(tmp_path):
    marker = tmp_path / "ran"
    repo = make_repo(tmp_path, f"touch {marker}\n")
    (repo / ".git" / "rebase-apply").mkdir()
    env = dict(ENV, CC_CHANGE_RECORDS_INDEX_WAIT="1")
    result = subprocess.run(["bash", str(repo / ".githooks" / "post-merge")], cwd=repo, env=env,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0
    log = repo / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "rebase still present" in log.read_text())
    assert not marker.exists()


def test_real_rebase_pull_with_local_commit_runs_job(tmp_path):
    """The case post-merge alone missed: pull.rebase=true plus a local commit fires only post-rewrite."""
    marker = tmp_path / "ran"
    origin = make_repo(tmp_path, f"echo run >> {marker}\n")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    git(clone, "config", "core.hooksPath", ".githooks")
    git(clone, "config", "pull.rebase", "true")
    git(origin, "commit", "-q", "--allow-empty", "-m", "remote")
    git(clone, "commit", "-q", "--allow-empty", "-m", "local")
    git(clone, "pull", "-q")
    log = clone / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "finished" in log.read_text())
    assert marker.read_text().split() == ["run"]
    assert not (clone / ".git" / "rebase-merge").exists()


def test_job_queues_regression_suites_and_spawns_no_claude(tmp_path):
    """Real regression_queue.py in the temp repo with a claude stub first on PATH: the hook lists the queue in the job log
    and the stub is never run."""
    scripts = ROOT / "claude-code-shared" / "scripts"
    repo = make_repo(tmp_path, "true\n")
    lane = repo / "claude-code-shared" / "scripts" / "learnings-lane"
    lane.mkdir(parents=True)
    for name in ("regression_queue", "config", "lane_loader"):
        shutil.copy(scripts / "learnings-lane" / f"{name}.py", lane / f"{name}.py")
    skill = repo / "claude-code-shared" / "skills" / "grill-me"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("grill")
    bench = repo / "claude-code-shared" / "skills" / "improve-skill-benchmarks" / "runs" / "grill-me"
    bench.mkdir(parents=True)
    (bench / "eval.json").write_text('{"scenarios": [{"name": "c1", "source_id": "g1"}]}')
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "skill")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    spawned = tmp_path / "claude-spawned"
    stub = bin_dir / "claude"
    stub.write_text(f"#!/bin/bash\necho spawned >> {spawned}\n")
    stub.chmod(0o755)
    env = dict(ENV, PATH=f"{bin_dir}:{ENV['PATH']}")
    result = subprocess.run(["bash", str(repo / ".githooks" / "post-merge")], cwd=repo, env=env, capture_output=True,
                       text=True, timeout=15)
    assert result.returncode == 0
    log = repo / ".git" / "change-records-job.log"
    assert wait_until(lambda: log.exists() and "regression queue finished with exit 0" in log.read_text())
    text = log.read_text()
    assert "regression queue: 1 skill(s)" in text and "grill-me: queued_since" in text
    assert not spawned.exists()


def test_job_saves_eligibility_before_the_metrics_line(tmp_path):
    """The hook calls eval_eligibility.py --save so eligibility state is written, ahead of the metrics step."""
    trace = tmp_path / "trace"
    repo = make_repo(tmp_path, "true\n", push_stub(trace))
    lane = repo / "claude-code-shared" / "scripts" / "learnings-lane"
    lane.mkdir(parents=True)
    body = f"import sys\nopen({str(trace)!r}, 'a').write('NAME ' + ' '.join(sys.argv[1:]) + '\\n')\n"
    (lane / "eval_eligibility.py").write_text(body.replace("NAME", "elig"))
    (lane / "lane_status.py").write_text(body.replace("NAME", "metrics"))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "stubs")
    run_hook(repo)
    assert wait_until(lambda: trace.exists() and "push" in trace.read_text(), secs=15)
    lines = trace.read_text().splitlines()
    assert lines[0].strip() == "elig --save"
    assert lines[1].startswith("metrics")
