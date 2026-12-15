"""Tests for scripts/slices/run_scorers.py with a stub claude on PATH."""
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "slices" / "run_scorers.py"
GOOD = {"complexity": 2, "explanation": "small", "review_flags": []}


def run(tmp_path, reply, *extra):
    stub = tmp_path / "claude"
    stub.write_text("#!/usr/bin/env bash\necho \"$@\" >> \"$STUB_ARGS\"\ncat >> \"$STUB_PROMPT\"\n"
                    "printf '%s' \"$STUB_REPLY\"\n")
    stub.chmod(0o755)
    (tmp_path / "config.json").write_text(json.dumps({"prompt_text": "BOT PROMPT", "adapter_text": "ADAPTER"}))
    (tmp_path / "specs.json").write_text(json.dumps([{"id": "S1"}, {"id": "S2"}]))
    env = dict(os.environ, PATH=f"{tmp_path}{os.pathsep}{os.environ['PATH']}", STUB_REPLY=reply,
               STUB_ARGS=str(tmp_path / "args"), STUB_PROMPT=str(tmp_path / "prompt"))
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--config", str(tmp_path / "config.json"),
         "--specs", str(tmp_path / "specs.json"), "--results", str(tmp_path / "results.json"), *extra],
        capture_output=True, text=True, env=env)


def test_scores_every_slice_with_no_tools(tmp_path):
    out = run(tmp_path, "```json\n" + json.dumps(GOOD) + "\n```")
    assert out.returncode == 0, out.stderr
    assert json.loads((tmp_path / "results.json").read_text()) == {"S1": GOOD, "S2": GOOD}
    args = (tmp_path / "args").read_text()
    assert "--agent slice-scorer --tools  --strict-mcp-config" in args
    assert "BOT PROMPT" in (tmp_path / "prompt").read_text()


def test_only_scores_named_slices(tmp_path):
    out = run(tmp_path, json.dumps(GOOD), "--only", "S2")
    assert out.returncode == 0, out.stderr
    assert list(json.loads((tmp_path / "results.json").read_text())) == ["S2"]


def test_bad_score_writes_nothing(tmp_path):
    out = run(tmp_path, json.dumps(dict(GOOD, complexity=11)))
    assert out.returncode == 1
    assert "S1" in out.stderr
    assert not (tmp_path / "results.json").exists()


def test_unknown_only_id_fails(tmp_path):
    out = run(tmp_path, json.dumps(GOOD), "--only", "S9")
    assert out.returncode == 1
    assert "S9" in out.stderr
