"""Lane state files are private: 0600 files, 0700 created dir, older loose files tightened, symlinks never followed.

Covers the shared helpers in config.py and their user:
tick_record (digest.log). All paths are tmp dirs; the real home is never touched.
"""
import importlib.util
import os
import stat
from pathlib import Path

import pytest

d = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, d / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


config = _load("private_config", "config.py")
tick_record = _load("private_tick_record", "tick_record.py")


def mode(p):
    return stat.S_IMODE(os.lstat(p).st_mode)


@pytest.fixture(autouse=True)
def umask0(monkeypatch, tmp_path):
    for k in ("LANE_STATE_DIR", "LEARNINGS_LANE_HOME"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    old = os.umask(0)  # prove the modes come from the code, not the umask
    yield
    os.umask(old)


# --- config helpers ---------------------------------------------------------


def test_ensure_private_dir_creates_0700_and_leaves_existing_alone(tmp_path):
    new = tmp_path / "a" / "b"
    config.ensure_private_dir(new)
    assert mode(new) == 0o700
    existing = tmp_path / "existing"
    existing.mkdir()
    os.chmod(existing, 0o755)
    config.ensure_private_dir(existing)
    assert mode(existing) == 0o755


def test_write_private_atomic_new_file_is_0600_and_leaves_no_temp(tmp_path):
    f = tmp_path / "s" / "x.json"
    config.write_private_atomic(f, "hello")
    assert f.read_text() == "hello" and mode(f) == 0o600 and mode(f.parent) == 0o700
    config.write_private_atomic(f, b"bytes")
    assert f.read_bytes() == b"bytes"
    assert [p.name for p in f.parent.iterdir()] == ["x.json"]


def test_write_private_atomic_tightens_loose_file(tmp_path):
    f = tmp_path / "x.json"
    f.write_text("old")
    os.chmod(f, 0o644)
    config.write_private_atomic(f, "new")
    assert f.read_text() == "new" and mode(f) == 0o600


def test_write_private_atomic_replaces_symlink_without_writing_through(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    f = tmp_path / "x.json"
    f.symlink_to(victim)
    config.write_private_atomic(f, "new")
    assert victim.read_text() == "keep"
    assert not f.is_symlink() and f.read_text() == "new" and mode(f) == 0o600


def test_write_private_atomic_failure_leaves_no_temp(tmp_path, monkeypatch):
    f = tmp_path / "x.json"
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("boom")))
    with pytest.raises(OSError):
        config.write_private_atomic(f, "x")
    assert list(tmp_path.iterdir()) == []


def test_open_private_append_new_is_0600_and_appends(tmp_path):
    f = tmp_path / "s" / "log"
    with config.open_private_append(f) as fh:
        fh.write("a\n")
    with config.open_private_append(f) as fh:
        fh.write("b\n")
    assert f.read_text() == "a\nb\n" and mode(f) == 0o600 and mode(f.parent) == 0o700


def test_open_private_append_tightens_loose_file(tmp_path):
    f = tmp_path / "log"
    f.write_text("old\n")
    os.chmod(f, 0o644)
    with config.open_private_append(f) as fh:
        fh.write("new\n")
    assert f.read_text() == "old\nnew\n" and mode(f) == 0o600


def test_open_private_append_refuses_symlink(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    f = tmp_path / "log"
    f.symlink_to(victim)
    with pytest.raises(OSError):
        config.open_private_append(f)
    assert victim.read_text() == "keep"


# --- users ------------------------------------------------------------------


def test_digest_log_appends_and_trims_unchanged(tmp_path):
    log = tmp_path / "s" / "digest.log"
    tick_record.append_digest(log, ["a", "b"], now="T1")
    tick_record.append_digest(log, ["c"], now="T2")
    assert log.read_text() == "T1 a\nT1 b\nT2 c\n"
    tick_record.append_digest(log, ["d"], max_bytes=12, now="T3")
    assert log.read_text() == "T3 d\n" or log.read_text().endswith("T3 d\n")
    assert mode(log) == 0o600


def test_committed_events_file_mode_untouched(tmp_path):
    ev = tmp_path / "learnings" / "lane-events.jsonl"
    ev.parent.mkdir()
    ev.write_text("")
    os.chmod(ev, 0o644)
    config.log_event(ev, {"event": "x"})
    assert mode(ev) == 0o644
