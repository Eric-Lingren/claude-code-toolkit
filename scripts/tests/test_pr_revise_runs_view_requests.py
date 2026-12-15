"""Revise Queue pane: banner click requests -> open_packet, stale drop, refused socket,
and the runs-view.sh loop picking a request up within about a second."""
import os
import pathlib
import subprocess
import sys
import time

import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
WATCHER_DIR = SCRIPTS / "pr-revise-watcher"
sys.path.insert(0, str(WATCHER_DIR))

import config  # noqa: E402
import open_request_kit  # noqa: E402
import runs_view  # noqa: E402


def row(pr, repo="Org/Repo", worktree="/wt", state="ready"):
    return {"key": f"{repo}#{pr}", "state": state, "waited": 1,
            "rec": {"pr": pr, "repo": repo, "worktree": worktree}}


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    opened = []
    monkeypatch.setattr(runs_view, "open_packet", lambda r: opened.append(r["key"]) or f"opened {r['key']}")
    return tmp_path, opened


def test_request_opens_exact_pr_through_open_packet(state):
    st, opened = state
    open_request_kit.add(str(st), "Org/Repo#22")
    msgs = runs_view.take_requests([row(21), row(22)])
    assert opened == ["Org/Repo#22"] and msgs == ["opened Org/Repo#22"]
    assert runs_view.take_requests([row(22)]) == []  # consumed


def test_same_pr_number_in_another_repo_is_not_confused(state):
    st, opened = state
    open_request_kit.add(str(st), "Org/B#5")
    runs_view.take_requests([row(5, repo="Org/A"), row(5, repo="Org/B")])
    assert opened == ["Org/B#5"]


def test_stale_request_is_dropped_not_opened(state):
    st, opened = state
    open_request_kit.add(str(st), "Org/Repo#22", now=time.time() - 3600)
    assert runs_view.take_requests([row(22)]) == []
    assert opened == []
    assert open_request_kit.take(str(st)) == []  # file removed


def test_request_for_a_packet_no_longer_ready_is_reported(state):
    st, opened = state
    open_request_kit.add(str(st), "Org/Repo#22")
    msgs = runs_view.take_requests([row(22, state="running")])
    assert opened == [] and "no ready packet" in msgs[0]


def test_failed_open_through_refused_socket_is_surfaced(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    wt = tmp_path / "wt"
    wt.mkdir()
    import alerts
    monkeypatch.setattr(alerts, "open_command",
                        lambda *a: "echo 'Failed to connect to socket' >&2; exit 1")
    open_request_kit.add(str(tmp_path), "Org/Repo#22")
    msgs = runs_view.take_requests([row(22, worktree=str(wt))])
    assert len(msgs) == 1 and "failed to open" in msgs[0] and "socket" in msgs[0]


def test_take_requests_cli_prints_nothing_when_none(tmp_path):
    env = {**os.environ, "PR_REVISE_WATCHER_HOME": str(tmp_path)}
    p = subprocess.run([sys.executable, str(WATCHER_DIR / "runs_view.py"), "--take-requests"],
                       env=env, capture_output=True, text=True, timeout=30)
    assert p.returncode == 0 and p.stdout.strip() == ""


def test_runs_view_loop_takes_a_request_within_a_few_seconds(tmp_path):
    env = {**os.environ, "PR_REVISE_WATCHER_HOME": str(tmp_path),
           "PR_REVISE_RUNS_VIEW_REFRESH_SECONDS": "30", "TERM": "dumb"}
    proc = subprocess.Popen(["bash", str(WATCHER_DIR / "runs-view.sh")], env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(2)  # first draw done
        open_request_kit.add(str(tmp_path), "Org/Repo#99")
        req_dir = tmp_path / "open-requests"
        deadline = time.time() + 3
        while time.time() < deadline and any(req_dir.iterdir()):
            time.sleep(0.1)
        assert not any(req_dir.iterdir()), "request not taken within 3s"
    finally:
        proc.kill()
        proc.wait()
