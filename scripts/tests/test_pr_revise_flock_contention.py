"""Contention tests for the flock guards in ledger._locked and switch._locked."""
import os
import pathlib
import subprocess
import sys
import threading
import time

SHARED = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SHARED / "scripts" / "pr-revise-watcher"))
import config  # noqa: E402
import ledger  # noqa: E402
import switch  # noqa: E402

HOLD_SECONDS = 1.0
HOLDER = (
    "import fcntl, sys, time\n"
    "f = open(sys.argv[1], 'w')\n"
    "fcntl.flock(f, fcntl.LOCK_EX)\n"
    "print('held', flush=True)\n"
    "time.sleep(float(sys.argv[2]))\n"
)


def _hold_in_child(lock_path):
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    child = subprocess.Popen([sys.executable, "-c", HOLDER, lock_path, str(HOLD_SECONDS)],
                             stdout=subprocess.PIPE, text=True)
    assert child.stdout.readline().strip() == "held"
    return child


def _assert_serialized(locked_cm, lock_path):
    child = _hold_in_child(lock_path)
    started = time.monotonic()
    entered = []

    def writer():
        with locked_cm():
            entered.append(time.monotonic() - started)

    t = threading.Thread(target=writer)
    t.start()
    time.sleep(0.3)
    assert not entered, "second writer entered while child held the lock"
    t.join(10)
    child.wait(10)
    assert entered and entered[0] >= HOLD_SECONDS - 0.4, entered


def test_ledger_lock_blocks_until_child_releases(tmp_path, monkeypatch):
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(tmp_path))
    _assert_serialized(ledger._locked, str(tmp_path / "ledger.lock"))


def test_ledger_observe_waits_for_lock_holder(tmp_path, monkeypatch):
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(tmp_path))
    child = _hold_in_child(str(tmp_path / "ledger.lock"))
    done = []
    t = threading.Thread(
        target=lambda: done.append(ledger.observe("o/r#1", [{"id": "A", "body": "x"}])))
    t.start()
    time.sleep(0.3)
    assert not done
    t.join(10)
    child.wait(10)
    assert done and ledger._load()["comments"]["A"]["pr"] == "o/r#1"


def test_switch_lock_blocks_until_child_releases(tmp_path, monkeypatch):
    lock = str(tmp_path / "switch.lock")
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    monkeypatch.setattr(config, "SWITCH_LOCK", lock)
    _assert_serialized(switch._locked, lock)
