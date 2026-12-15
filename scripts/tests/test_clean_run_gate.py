import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "learning" / "clean-run-gate.py"


def run(tmp_path, entries):
    p = tmp_path / "t.jsonl"
    p.write_text("\n".join(json.dumps(e) for e in entries))
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--transcript", str(p)],
        capture_output=True, text=True,
    ).stdout.strip()


def user(content):
    return {"type": "user", "message": {"content": content}}


def test_clean(tmp_path):
    out = run(tmp_path, [user("build the thing"),
                         user([{"type": "tool_result", "content": "ok"}])])
    assert out == "clean"


def test_tool_error(tmp_path):
    out = run(tmp_path, [user([{"type": "tool_result", "is_error": True, "content": "x"}])])
    assert out == "signals: tool_error"


def test_user_correction(tmp_path):
    assert run(tmp_path, [user("no, that's wrong")]) == "signals: user_correction"


def test_missing_transcript_fails_open(tmp_path):
    r = subprocess.run([sys.executable, "-I", str(SCRIPT), "--transcript", "null"],
                       capture_output=True, text=True)
    assert r.stdout.strip() == "signals: no-transcript"
