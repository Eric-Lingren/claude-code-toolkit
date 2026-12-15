"""Digest log (tick_record.append_digest): timestamped lines, trimmed to the newest whole lines under the size bound."""
import importlib.util
import re
from pathlib import Path


d = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("tick_record_under_test", d / "tick_record.py")
tr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tr)

TS = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ ")


def test_size_bound_keeps_file_under_limit_and_newest_lines(tmp_path):
    log = tmp_path / "digest.log"
    for i in range(50):
        tr.append_digest(log, [f"line number {i:03d} padding padding"], max_bytes=300, now="2026-11-04T10:00:00Z")
        assert log.stat().st_size <= 300
    lines = log.read_text().splitlines()
    assert lines[-1].endswith("line number 049 padding padding")
    assert all(TS.match(l) for l in lines)  # never a cut-in-half line


def test_oversized_single_entry_still_bounded(tmp_path):
    log = tmp_path / "digest.log"
    tr.append_digest(log, ["x" * 1000], max_bytes=100, now="2026-11-04T10:00:00Z")
    assert log.stat().st_size <= 100


def test_default_limit_comes_from_config():
    assert isinstance(tr.config.DIGEST_LOG_MAX_BYTES, int) and tr.config.DIGEST_LOG_MAX_BYTES > 0
