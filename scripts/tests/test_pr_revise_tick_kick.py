"""A finished pr-revise worker kicks one watcher tick right away (tick_kick.py, pipeline.main).

Nothing real runs: launchctl is a fake binary (PR_REVISE_WATCHER_LAUNCHCTL) that logs its
arguments; the worker is a stub that runs the real pipeline.main with a stubbed pipeline.run.
The kicked tick itself is the watcher harness's in-process tick.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_pr_revise_watcher as twm  # noqa: E402
from test_pr_revise_watcher import (  # noqa: E402,F401
    WATCHER, WIDGETS, W, open_pr, start, w, write_exec,
)

import config  # noqa: E402
import pipeline  # noqa: E402
import revise_events  # noqa: E402
import run_supervision  # noqa: E402
import tick_kick  # noqa: E402

LABEL_TARGET = f"gui/{os.getuid()}/local.pr-revise-watcher"

FAKE_LAUNCHCTL = """#!/usr/bin/env bash
echo "$*" >> "$KICK_LOG"
if [ -n "$KICK_WATCH_PID" ]; then
  if kill -0 "$KICK_WATCH_PID" 2>/dev/null; then echo "pid-alive" >> "$KICK_LOG"; else echo "pid-gone" >> "$KICK_LOG"; fi
fi
exit "${KICK_EXIT:-0}"
"""

# The worker the watcher launches: the real pipeline.main around a stubbed pipeline.run.
WORKER = """#!/usr/bin/env python3
import json, os, sys
sys.path.insert(0, %r)
import pipeline
def fake_run(repo, pr, worktree=None, run_dir=None, **kw):
    os.makedirs(run_dir, exist_ok=True)
    status = os.environ.get("STUB_STATUS", "done")
    res = {"status": status, "errors": [] if status == "done" else ["boom"], "piles": {"fix": 1}}
    with open(os.path.join(run_dir, "run.json"), "w") as fh:
        json.dump(res, fh)
    return res
pipeline.run = fake_run
sys.exit(pipeline.main())
""" % str(WATCHER)


@pytest.fixture
def kick_env(tmp_path, monkeypatch):
    log = tmp_path / "kick.log"
    fake = write_exec(tmp_path / "fake-launchctl", FAKE_LAUNCHCTL)
    monkeypatch.setenv("PR_REVISE_WATCHER_LAUNCHCTL", str(fake))
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("KICK_LOG", str(log))
    monkeypatch.delenv("PR_REVISE_WATCHER_LABEL", raising=False)
    monkeypatch.delenv("KICK_EXIT", raising=False)
    monkeypatch.delenv("KICK_WATCH_PID", raising=False)
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path / "state"))

    def lines():
        return log.read_text().splitlines() if log.exists() else []

    def wait_lines(n, timeout=10):
        deadline = time.time() + timeout
        while time.time() < deadline and len(lines()) < n:
            time.sleep(0.05)
        return lines()
    return lines, wait_lines, tmp_path


@pytest.fixture
def no_wait(monkeypatch):
    """pipeline.main runs in the pytest process here, which never exits: do not wait for it."""
    monkeypatch.setenv("PR_REVISE_WATCHER_KICK_WAIT_SECONDS", "0")


def kicks(lines):
    return [l for l in lines if l.startswith("kickstart")]


# --- kick() itself ---------------------------------------------------------------------


def test_kick_runs_kickstart_without_dash_k_on_the_watcher_job(kick_env):
    lines, _wait, _tmp = kick_env
    assert tick_kick.kick() is True
    assert lines() == [f"kickstart {LABEL_TARGET}"]
    assert "-k" not in lines()[0].split()


def test_kick_honors_the_label_override(kick_env, monkeypatch):
    lines, _wait, _tmp = kick_env
    monkeypatch.setenv("PR_REVISE_WATCHER_LABEL", "local.other")
    tick_kick.kick()
    assert lines() == [f"kickstart gui/{os.getuid()}/local.other"]


def test_failed_kickstart_is_swallowed_and_logged(kick_env, monkeypatch):
    lines, _wait, tmp = kick_env
    monkeypatch.setenv("KICK_EXIT", "113")
    assert tick_kick.kick() is False
    assert "exit 113" in (tmp / "state" / "tick-kick.log").read_text()


def test_missing_launchctl_binary_is_swallowed(kick_env, monkeypatch):
    _lines, _wait, tmp = kick_env
    monkeypatch.setenv("PR_REVISE_WATCHER_LAUNCHCTL", str(tmp / "does-not-exist"))
    assert tick_kick.kick() is False
    assert "failed" in (tmp / "state" / "tick-kick.log").read_text()


def test_kick_waits_for_the_worker_to_exit_first(kick_env, monkeypatch):
    lines, _wait, _tmp = kick_env
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.6)"])
    monkeypatch.setenv("KICK_WATCH_PID", str(sleeper.pid))
    t0 = time.monotonic()
    tick_kick.kick_after(sleeper.pid, wait=10)
    sleeper.wait()
    assert time.monotonic() - t0 >= 0.4
    assert lines() == [f"kickstart {LABEL_TARGET}", "pid-gone"]


def test_kick_still_fires_when_the_worker_outlives_the_wait(kick_env, monkeypatch):
    lines, _wait, _tmp = kick_env
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        monkeypatch.setenv("KICK_WATCH_PID", str(sleeper.pid))
        tick_kick.kick_after(sleeper.pid, wait=0.2)
        assert lines() == [f"kickstart {LABEL_TARGET}", "pid-alive"]
    finally:
        sleeper.kill()
        sleeper.wait()


# --- pipeline.main end of run ----------------------------------------------------------


@pytest.mark.parametrize("status,code", [("done", 0), ("failed", 1)])
def test_worker_finish_kicks_one_tick_for_success_and_failure(kick_env, no_wait, monkeypatch, status, code):
    _lines, wait_lines, _tmp = kick_env
    monkeypatch.setenv("PR_REVISE_WORKER", "1")
    monkeypatch.setattr(pipeline, "run", lambda *a, **k: {"status": status})
    assert pipeline.main(["run", "--repo", WIDGETS, "--pr", "7"]) == code
    assert kicks(wait_lines(1)) == [f"kickstart {LABEL_TARGET}"]


def test_a_crashing_run_still_kicks_and_still_raises(kick_env, no_wait, monkeypatch):
    _lines, wait_lines, _tmp = kick_env
    monkeypatch.setenv("PR_REVISE_WORKER", "1")

    def boom(*a, **k):
        raise RuntimeError("worker blew up")
    monkeypatch.setattr(pipeline, "run", boom)
    with pytest.raises(RuntimeError):
        pipeline.main(["run", "--repo", WIDGETS, "--pr", "7"])
    assert len(kicks(wait_lines(1))) == 1


def test_failed_kickstart_leaves_the_run_result_intact(kick_env, no_wait, monkeypatch):
    _lines, wait_lines, tmp = kick_env
    monkeypatch.setenv("PR_REVISE_WORKER", "1")
    monkeypatch.setenv("KICK_EXIT", "1")
    monkeypatch.setattr(pipeline, "run", lambda *a, **k: {"status": "done"})
    assert pipeline.main(["run", "--repo", WIDGETS, "--pr", "7"]) == 0
    wait_lines(1)
    deadline = time.time() + 10
    log = tmp / "state" / "tick-kick.log"
    while time.time() < deadline and not log.exists():
        time.sleep(0.05)
    assert "exit 1" in log.read_text()


def test_manual_run_without_the_worker_flag_never_kicks(kick_env, monkeypatch):
    lines, _wait, _tmp = kick_env
    monkeypatch.delenv("PR_REVISE_WORKER", raising=False)
    monkeypatch.setattr(pipeline, "run", lambda *a, **k: {"status": "done"})
    assert pipeline.main(["run", "--repo", WIDGETS, "--pr", "7"]) == 0
    time.sleep(0.5)
    assert lines() == []


# --- with the watcher: one tick closes the run, one banner, no second state writer -----


@pytest.fixture
def kw(w, kick_env, monkeypatch):
    """The watcher harness with the stub worker that runs pipeline.main and a fake launchctl."""
    lines, wait_lines, tmp = kick_env
    monkeypatch.setattr(config, "STATE_DIR", str(w.state))
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(w.state))
    w.worker = write_exec(tmp / "kick-worker.py", WORKER)
    monkeypatch.setenv("PR_REVISE_WATCHER_PIPELINE", str(w.worker))
    (w.stub_dir / "hold").unlink()
    return w, lines, wait_lines


def wait_for_worker_exit(w):
    deadline = time.time() + 10
    while time.time() < deadline:
        runs = [json.loads(p.read_text()) for p in (w.state / "runs").glob("*/run.json")]
        if runs and not any(run_supervision.pid_alive(r["pid"]) for r in runs):
            return
        time.sleep(0.05)
    raise AssertionError("worker did not exit")


def test_finished_run_kicks_one_tick_that_marks_done_and_fires_one_banner(kw):
    w, lines, wait_lines = kw
    w.tick([start(WIDGETS, 7, ["c1"])])
    state_before_kick = (w.state / "state.json").read_text()
    wait_for_worker_exit(w)
    assert kicks(wait_lines(1)) == [f"kickstart {LABEL_TARGET}"]
    # The kick itself touched no watcher state: the tick is the only writer.
    assert (w.state / "state.json").read_text() == state_before_kick
    assert w.state_json()["prs"][f"{WIDGETS}#7"]["state"] == "running"

    w.tick([open_pr(WIDGETS, 7)])  # the kicked tick
    assert w.state_json()["prs"][f"{WIDGETS}#7"]["state"] == "done"
    assert w.event_types().count(revise_events.RUN_DONE) == 1
    assert w.notify_log.read_text().count("PR revise finished") == 1

    w.tick([open_pr(WIDGETS, 7)])  # the regular tick after it: no second banner
    assert w.notify_log.read_text().count("PR revise finished") == 1
    assert w.event_types().count(revise_events.RUN_DONE) == 1
    assert len(kicks(lines())) == 1


def test_failed_run_kicks_a_tick_that_records_the_failure(kw):
    w, lines, wait_lines = kw
    os.environ["STUB_STATUS"] = "failed"
    try:
        w.tick([start(WIDGETS, 7, ["c1"])])
        wait_for_worker_exit(w)
        assert len(kicks(wait_lines(1))) == 1
        w.tick([open_pr(WIDGETS, 7)])
    finally:
        del os.environ["STUB_STATUS"]
    assert w.event_types().count(revise_events.RUN_FAILED) == 1
    assert "PR revise finished" not in (w.notify_log.read_text() if w.notify_log.exists() else "")


def test_failed_kickstart_leaves_the_run_for_the_next_regular_tick(kw, monkeypatch):
    w, _lines, wait_lines = kw
    monkeypatch.setenv("KICK_EXIT", "113")
    w.tick([start(WIDGETS, 7, ["c1"])])
    wait_for_worker_exit(w)
    wait_lines(1)
    # no kicked tick happened; the run result is still there for the next regular tick
    assert w.state_json()["prs"][f"{WIDGETS}#7"]["state"] == "running"
    result = next((w.state / "runs").glob("*/out/run.json"))
    assert json.loads(result.read_text())["status"] == "done"
    w.tick([open_pr(WIDGETS, 7)])
    assert w.state_json()["prs"][f"{WIDGETS}#7"]["state"] == "done"
    assert w.notify_log.read_text().count("PR revise finished") == 1


def test_tick_kick_is_not_a_second_state_writer():
    src = (WATCHER / "tick_kick.py").read_text()
    for name in ("STATE_PATH", "save_state", "import alerts", "import packet_status", "import watcher"):
        assert name not in src
