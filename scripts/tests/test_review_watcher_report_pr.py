"""Tests for review-watcher/report-pr.py (sidebar PR link for review workspaces).

A throwaway unix socket stands in for cmux. The real cmux is never touched.
"""

import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "review-watcher" / "report-pr.py"
URL = "https://github.com/acme/app/pull/42"


def _run(env_extra, *args):
    env = {k: v for k, v in os.environ.items()
           if k not in ("CMUX_SOCKET_PATH", "CMUX_TAB_ID", "CMUX_PANEL_ID")}
    env["CMUX_REPORT_PR_RESEND"] = ""
    env.update(env_extra)
    return subprocess.run([sys.executable, str(SCRIPT), *args],
                          env=env, capture_output=True, text=True, timeout=10)


def _fake_cmux(conns=1):
    """Listening unix socket for `conns` connections; returns (path, received-bytes list, thread)."""
    # Short dir: AF_UNIX paths are capped near 104 bytes on macOS.
    path = os.path.join(tempfile.mkdtemp(dir="/tmp"), "c.sock")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(conns)
    got = []

    def serve():
        for _ in range(conns):
            conn, _ = srv.accept()
            with conn:
                while chunk := conn.recv(4096):
                    got.append(chunk)
        srv.close()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    return path, got, t


def test_sends_report_pr_for_calling_pane():
    path, got, t = _fake_cmux()
    r = _run({"CMUX_SOCKET_PATH": path, "CMUX_TAB_ID": "TAB-1", "CMUX_PANEL_ID": "PANEL-2"},
             "42", URL)
    t.join(5)
    assert r.returncode == 0
    assert b"".join(got).decode() == (
        f"report_pr 42 {URL} --state=open --tab=TAB-1 --panel=PANEL-2\n")


def test_resends_after_each_delay():
    # cmux's first-prompt PR probe sends clear_pr after our first send; the
    # resend loop sends again so the link sticks.
    path, got, t = _fake_cmux(conns=3)
    line = f"report_pr 42 {URL} --state=open --tab=TAB-1 --panel=PANEL-2\n"
    r = _run({"CMUX_SOCKET_PATH": path, "CMUX_TAB_ID": "TAB-1", "CMUX_PANEL_ID": "PANEL-2",
              "CMUX_REPORT_PR_RESEND": "0.3,0.6"}, "42", URL)
    assert r.returncode == 0
    t.join(5)
    assert not t.is_alive()
    assert b"".join(got).decode() == line * 3


def test_empty_resend_sends_once_and_exits_fast():
    path, got, t = _fake_cmux()
    start = time.monotonic()
    r = _run({"CMUX_SOCKET_PATH": path, "CMUX_TAB_ID": "TAB-1", "CMUX_PANEL_ID": "PANEL-2",
              "CMUX_REPORT_PR_RESEND": ""}, "42", URL)
    elapsed = time.monotonic() - start
    t.join(5)
    assert r.returncode == 0
    assert elapsed < 1
    assert b"".join(got).decode() == (
        f"report_pr 42 {URL} --state=open --tab=TAB-1 --panel=PANEL-2\n")


def _ppid(pid):
    out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)],
                         capture_output=True, text=True).stdout.strip()
    return int(out) if out else -1


def _is_descendant(pid, ancestor):
    # cmux's default `cmuxOnly` socket mode walks the peer's ppid chain and
    # denies the line unless it reaches the cmux process.
    for _ in range(128):
        if pid == ancestor:
            return True
        if pid <= 1:
            return False
        pid = _ppid(pid)
    return False


def _pids_running(needle):
    out = subprocess.run(["ps", "-axo", "pid=,command="],
                         capture_output=True, text=True).stdout
    return [int(line.split(None, 1)[0]) for line in out.splitlines()
            if needle in line and "ps -axo" not in line]


def test_resend_stays_in_cmux_process_tree():
    # This test stands in for cmux; the shell stands in for the pane shell,
    # which outlives report-pr.py while Claude runs. A resend sender that
    # outlives its parent is reparented to launchd (ppid 1), and cmux denies
    # its line, so the clear_pr from the first prompt wins and the link is lost.
    url = f"{URL}?probe={os.getpid()}-{time.time_ns()}"
    env = {k: v for k, v in os.environ.items() if not k.startswith("CMUX_")}
    env.update({"CMUX_SOCKET_PATH": "/tmp/no-such-cmux.sock", "CMUX_TAB_ID": "T",
                "CMUX_PANEL_ID": "P", "CMUX_REPORT_PR_RESEND": "1.5"})
    shell = subprocess.Popen(
        ["/bin/sh", "-c", f'"$0" "$1" 42 "$2"; sleep 3', sys.executable, str(SCRIPT), url],
        env=env)
    try:
        time.sleep(0.5)
        senders = _pids_running(url)
        assert senders, "no resend pending"
        assert all(_is_descendant(pid, os.getpid()) for pid in senders), (
            f"resend sender left cmux's process tree: ppids {[_ppid(p) for p in senders]}")
    finally:
        for pid in _pids_running(url):
            try:
                os.kill(pid, 9)
            except OSError:
                pass
        shell.kill()
        shell.wait()


def test_outside_cmux_is_a_silent_noop():
    r = _run({}, "42", URL)
    assert (r.returncode, r.stdout, r.stderr) == (0, "", "")


def test_dead_socket_never_fails():
    r = _run({"CMUX_SOCKET_PATH": "/tmp/no-such-cmux.sock", "CMUX_TAB_ID": "T",
              "CMUX_PANEL_ID": "P"}, "42", URL)
    assert (r.returncode, r.stderr) == (0, "")


def test_usage_error():
    assert _run({}, "42").returncode == 2
