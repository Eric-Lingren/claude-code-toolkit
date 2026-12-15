"""validator_stage.py: claude-call failures, validator retries, pmap, row loading, lane-target paths, retarget slugs.

Every test here drives validator_stage directly."""
import importlib.util
import json
import stat
from pathlib import Path

import pytest

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def load(name):
    spec = importlib.util.spec_from_file_location(name, lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


vs = load("validator_stage")


def test_prompts_come_from_the_lane_prompt_files():
    assert "You are a learning validation agent" in vs.VALIDATOR_PROMPT.read_text()
    assert "You are drafting ONE requirement" in (lane_dir / "drafter_prompt.md").read_text()


def test_call_claude_raises_on_nonzero_exit(tmp_path, monkeypatch):
    bad = tmp_path / "claude"
    bad.write_text("#!/bin/sh\necho partial\necho 'auth failed' >&2\nexit 3\n")
    bad.chmod(bad.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("CLAUDE_BIN", str(bad))
    with pytest.raises(vs.ClaudeCallError, match="exited 3"):
        vs.call_claude("hi", vs.config.DRAFTER_MODEL)


def test_call_claude_raises_on_timeout(tmp_path, monkeypatch):
    slow = tmp_path / "claude"
    slow.write_text("#!/bin/sh\nsleep 5\n")
    slow.chmod(slow.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("CLAUDE_BIN", str(slow))
    monkeypatch.setenv("CLAUDE_CALL_TIMEOUT_S", "0.2")
    with pytest.raises(vs.ClaudeCallError, match="timed out"):
        vs.call_claude("hi", vs.config.DRAFTER_MODEL)


def test_shell_agent_raises_on_nonzero_exit_and_timeout(monkeypatch):
    with pytest.raises(vs.ClaudeCallError, match="exited 2"):
        vs.shell_agent("echo '{}'; exit 2")({})
    monkeypatch.setenv("CLAUDE_CALL_TIMEOUT_S", "0.2")
    with pytest.raises(vs.ClaudeCallError, match="timed out"):
        vs.shell_agent("sleep 5")({})


def test_malformed_validator_output_retries_then_raises_never_stale(monkeypatch):
    calls = []
    monkeypatch.setattr(vs, "call_claude", lambda *args, **kwargs: calls.append(1) or "not json")
    with pytest.raises(vs.ClaudeCallError, match="malformed validator output"):
        vs.validate({"id": "L1", "improves": "demo", "improves_type": "skill"})
    assert len(calls) == vs.VALIDATE_ATTEMPTS


def test_malformed_validator_output_recovers_on_retry(monkeypatch):
    outs = iter(["garbage", json.dumps({"id": "L1", "verdict": "valid", "reason": "ok", "file_path": "x"})])
    monkeypatch.setattr(vs, "call_claude", lambda *args, **kwargs: next(outs))
    assert vs.validate({"id": "L1", "improves": "demo", "improves_type": "skill"})["verdict"] == "valid"


def test_pmap_preserves_order_and_propagates_errors():
    assert vs.pmap(lambda value: value * 2, [1, 2, 3, 4, 5]) == [2, 4, 6, 8, 10]

    def boom(value):
        if value == 3:
            raise vs.ClaudeCallError("x")
        return value
    with pytest.raises(vs.ClaudeCallError):
        vs.pmap(boom, [1, 2, 3, 4])


def test_load_rows_only_confirmed_captured(tmp_path):
    base = {"improves": "t", "timestamp": "2026-01-01T00:00:00Z"}
    rows = [
        dict(base, id="a", confidence="confirmed", status="captured"),
        dict(base, id="b", confidence="candidate", status="captured"),
        dict(base, id="c", confidence="confirmed", status="applied"),
    ]
    file_path = tmp_path / "l.jsonl"
    file_path.write_text("\n".join(json.dumps(learning_row) for learning_row in rows))
    assert [row["id"] for row in vs.load_rows(file_path, "t")] == ["a"]


def test_lane_target_resolves_to_lane_script_files(tmp_path, monkeypatch):
    lane = tmp_path / "scripts" / "learnings-lane"
    lane.mkdir(parents=True)
    for file_name in ("lane_x.py", "lane_b.sh", "contract.json", "notes.txt"):
        (lane / file_name).write_text("x")
    (lane / "sub.py").mkdir()
    monkeypatch.setenv("LANE_SHARED_ROOT", str(tmp_path))
    got = vs.type_paths(vs.config.LANE_TARGET, vs.config.LANE_TARGET_TYPE)
    assert got == [str(lane / file_name_2) for file_name_2 in ("contract.json", "lane_b.sh", "lane_x.py")]
    # other slugs still resolve under skills/agents/resources/contracts
    assert vs.type_paths("tdd", "skill")[0] == str(tmp_path / "skills" / "tdd" / "SKILL.md")


def test_usable_retarget_rejects_trailing_newline_slug():
    ok = {"suggested_improves": "x", "suggested_improves_type": "skill"}
    assert vs.usable_retarget(ok)
    assert not vs.usable_retarget({**ok, "suggested_improves": "x\n"})
