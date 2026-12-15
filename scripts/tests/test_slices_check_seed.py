"""Tests for scripts/slices/check_seed.py."""

import json
import pathlib
import subprocess
import sys

SHARED = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = SHARED / "scripts" / "slices" / "check_seed.py"


def _seed(status="ready", threads=()):
    return {
        "schema_version": "4",
        "producer": "to-seed",
        "source": None,
        "title": "Example seed",
        "slug": "example-seed",
        "created": "2026-12-02T00:00:00Z",
        "status": status,
        "summary": "A summary.",
        "decisions": ["Decide one thing"],
        "open_threads": [
            {"id": f"ot-00{i}", "text": text, "first_seen_iteration": 1}
            for i, text in enumerate(threads, 1)
        ],
        "next_action": "Run /to-tasks",
    }


def _run(tmp_path, data):
    path = tmp_path / "seed.json"
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(path)], capture_output=True, text=True
    )
    return result, path


def test_ready_seed_exits_zero_and_prints_slug(tmp_path):
    result, _ = _run(tmp_path, _seed())
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "example-seed"


def test_draft_seed_exits_two_and_lists_both_threads(tmp_path):
    data = _seed("draft", ["Which store should hold state?", "Do we migrate old rows?"])
    result, path = _run(tmp_path, data)
    assert result.returncode == 2, result.stderr
    assert "Which store should hold state?" in result.stdout
    assert "Do we migrate old rows?" in result.stdout
    assert f"/grill-me {path}" in result.stdout
    assert "/to-seed again" in result.stdout


def test_schema_invalid_exits_one_with_validator_stderr(tmp_path):
    data = _seed()
    del data["slug"]
    result, _ = _run(tmp_path, data)
    assert result.returncode == 1
    assert result.stderr.strip() != ""
    assert "slug" in result.stderr


def test_help_exits_zero():
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True
    )
    assert result.returncode == 0
    assert "seed_path" in result.stdout
