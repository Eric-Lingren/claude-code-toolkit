"""lane-events.jsonl is append-only; config.trim_jsonl caps it to its newest whole lines.

Concurrency: trim_jsonl rewrites the file, so it is only called where nothing else appends.
"""
import importlib.util
import json
import os
import stat
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "events_trim_config", Path(__file__).resolve().parent.parent / "learnings-lane" / "config.py")
config = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(config)


def _line(i, pad=40):
    return json.dumps({"event": "e", "n": i, "pad": "p" * pad}) + "\n"


def _write(path, n, pad=40, first=10):
    path.write_text("".join(_line(first + i, pad) for i in range(n)))
    return path


def _ns(path):
    return [json.loads(line)["n"] for line in path.read_text().splitlines()]


def test_under_cap_file_is_untouched_and_not_rewritten(tmp_path):
    f = _write(tmp_path / "ev.jsonl", 10)
    before, ino = f.read_bytes(), f.stat().st_ino
    assert config.trim_jsonl(f, max_bytes=len(before), keep_bytes=100) is False
    assert f.read_bytes() == before and f.stat().st_ino == ino


def test_missing_file_is_a_noop(tmp_path):
    assert config.trim_jsonl(tmp_path / "none.jsonl", 10, 5) is False


def test_over_cap_keeps_newest_whole_lines_in_order_valid_json(tmp_path):
    f = _write(tmp_path / "ev.jsonl", 100)
    size = f.stat().st_size
    assert config.trim_jsonl(f, max_bytes=size - 1, keep_bytes=size // 2 + 7) is True  # cut lands mid-line
    ns = _ns(f)  # every remaining line parses
    assert ns == list(range(ns[0], 110)) and 0 < len(ns) < 100
    assert f.stat().st_size <= size // 2 + 7
    assert f.read_bytes().endswith(b"\n")


def test_cut_exactly_on_a_line_boundary_keeps_that_line(tmp_path):
    f = _write(tmp_path / "ev.jsonl", 20)  # n = 10..29, all the same width
    one = len(_line(10).encode())
    config.trim_jsonl(f, max_bytes=1, keep_bytes=one * 5)
    assert _ns(f) == [25, 26, 27, 28, 29]


def test_single_line_longer_than_keep_empties_rather_than_leaving_a_partial(tmp_path):
    f = _write(tmp_path / "ev.jsonl", 3, pad=500)
    config.trim_jsonl(f, max_bytes=1, keep_bytes=50)
    assert f.read_bytes() == b""


def test_trim_is_atomic_replace_and_leaves_no_temp_file(tmp_path, monkeypatch):
    f = _write(tmp_path / "ev.jsonl", 100)
    f.chmod(0o640)
    seen = {}
    real = os.replace

    def spy(src, dst):
        seen["tmp_exists_before"] = Path(src).exists()
        seen["old_intact"] = Path(dst).read_bytes() == full
        return real(src, dst)

    full = f.read_bytes()
    monkeypatch.setattr(os, "replace", spy)
    assert config.trim_jsonl(f, 1, 500)
    assert seen == {"tmp_exists_before": True, "old_intact": True}  # old file whole until the swap
    assert [p.name for p in tmp_path.glob("ev.jsonl*")] == ["ev.jsonl"]
    assert stat.S_IMODE(f.stat().st_mode) == 0o640


def test_failed_trim_leaves_file_whole_removes_temp_and_never_raises(tmp_path, monkeypatch):
    f = _write(tmp_path / "ev.jsonl", 100)
    full = f.read_bytes()

    def boom(src, dst):
        raise OSError("disk gone")

    monkeypatch.setattr(os, "replace", boom)
    assert config.trim_jsonl(f, 1, 500) is False
    assert f.read_bytes() == full
    assert [p.name for p in tmp_path.glob("ev.jsonl*")] == ["ev.jsonl"]


def test_log_event_after_trim_appends_normally(tmp_path):
    f = tmp_path / "lane-events.jsonl"
    for i in range(50):
        config.log_event(f, {"event": "e", "n": i})
    config.trim_jsonl(f, 1, 600)
    config.log_event(f, {"event": "e", "n": 50})
    ns = _ns(f)
    assert ns[-1] == 50 and ns == sorted(ns) and ns[0] > 0
