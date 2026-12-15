"""Characterization of the validator half (claude call helpers, eligibility, verdict kind to status), run against
validator_stage.py. test_lane_validator_stage.py holds the same expectations as direct unit tests."""
import importlib.util
import json
import os
import stat
import subprocess
import time
from pathlib import Path

import pytest

from lane_stage_run import run_stages

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def load(name):
    spec = importlib.util.spec_from_file_location(name + "_baseline", lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hr = load("validator_stage")

ROW = {"id": "L1", "improves": "demo", "improves_type": "skill", "problem": "p", "lesson": "l", "fix": "f"}


def script(tmp_path, body):
    file_path = tmp_path / "claude"
    file_path.write_text("#!/bin/sh\n" + body)
    file_path.chmod(file_path.stat().st_mode | stat.S_IXUSR)
    return file_path


def test_eligibility_filter():
    base = {"improves": "t", "timestamp": "2026-01-01T00:00:00Z", "confidence": "confirmed"}
    assert hr.is_eligible_row(base, "t")
    assert hr.is_eligible_row(dict(base, status="captured"), "t")
    assert not hr.is_eligible_row(dict(base, status="applied"), "t")
    assert not hr.is_eligible_row(dict(base, confidence="candidate"), "t")
    assert not hr.is_eligible_row(dict(base, improves=None), "t")
    assert not hr.is_eligible_row(base, "other")


def test_load_rows_filters_by_target_and_skips_bad_lines(tmp_path):
    base = {"timestamp": "2026-01-01T00:00:00Z", "confidence": "confirmed"}
    file_path = tmp_path / "l.jsonl"
    file_path.write_text("\n".join([json.dumps(dict(base, id="a", improves="t")), "{bad", "",
                            json.dumps(dict(base, id="b", improves="other"))]))
    assert [row["id"] for row in hr.load_rows(file_path, "t")] == ["a"]
    assert hr.load_rows(tmp_path / "missing.jsonl", "t") == []


def test_call_timeout_default_is_600_and_env_overrides(monkeypatch):
    monkeypatch.delenv("CLAUDE_CALL_TIMEOUT_S", raising=False)
    assert hr.call_timeout() == 600
    monkeypatch.setenv("CLAUDE_CALL_TIMEOUT_S", "1.5")
    assert hr.call_timeout() == 1.5


def test_claude_call_uses_restricted_args_and_explicit_model(tmp_path, monkeypatch):
    log = tmp_path / "argv.log"
    stub = script(tmp_path, f'printf "%s\\n" "$@" > {log}\necho ok\n')
    monkeypatch.setenv("CLAUDE_BIN", str(stub))
    monkeypatch.delenv("LANE_COST_FILE", raising=False)
    assert hr.call_claude("the prompt", hr.config.VALIDATOR_MODEL).strip() == "ok"
    argv = log.read_text().splitlines()
    assert argv[:2] == ["-p", "the prompt"]
    assert argv[argv.index("--model") + 1] == hr.config.VALIDATOR_MODEL
    assert argv[argv.index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    denied = argv[argv.index("--disallowedTools") + 1].split(",")
    assert {"Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Task", "Agent"} <= set(denied)
    assert "--output-format" not in argv


def test_timeout_kills_the_whole_process_group(tmp_path, monkeypatch):
    pidfile = tmp_path / "child.pid"
    stub = script(tmp_path, f"sleep 30 &\necho $! > {pidfile}\nwait\n")
    monkeypatch.setenv("CLAUDE_BIN", str(stub))
    monkeypatch.setenv("CLAUDE_CALL_TIMEOUT_S", "0.5")
    with pytest.raises(hr.ClaudeCallError, match="timed out after 0.5s"):
        hr.call_claude("hi", hr.config.VALIDATOR_MODEL)
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    os.kill(pid, 9)
    pytest.fail("grandchild survived the timeout")


def test_validator_prompt_is_filled_with_row_and_candidate_paths(monkeypatch):
    seen = []
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: ["/p/a.md"])
    monkeypatch.setattr(hr, "call_claude", lambda prompt, model, **kwargs: seen.append((prompt, model)) or '{"id": "L1", "verdict": "valid"}')
    hr.validate(dict(ROW, requirements=[{"requirement_id": "R1"}]))
    prompt, model = seen[0]
    assert model == hr.config.VALIDATOR_MODEL
    assert "/p/a.md" in prompt and "R1" in prompt and "L1" in prompt


def repo_with(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    doc_path = repo / "a.md"
    doc_path.write_text("# A\nline one\n")
    for git_args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "."], ["commit", "-qm", "i"]):
        subprocess.run(["git", *git_args], cwd=repo, check=True)
    return repo, doc_path


CASES = [
    ({"verdict": "no_longer_relevant", "reason": "gone"}, ("stale", "gone")),
    ({"verdict": "no_longer_relevant"}, ("stale", "no_longer_relevant")),
    ({"verdict": "valid"}, ("needs-human-review", "valid_without_file_path")),
    ({"verdict": "partial"}, ("needs-human-review", "partial_without_file_path")),
    ({"verdict": "invalid", "reason": "bad"}, ("invalid", "bad")),
    ({"verdict": "invalid"}, ("invalid", "invalid")),
    ({"verdict": "no_applicable_target"}, ("invalid", "no_applicable_target")),
    ({"verdict": "misrouted", "reason": "elsewhere"}, ("invalid", "elsewhere")),
    ({"verdict": "misrouted", "suggested_improves": "x", "suggested_improves_type": "skill"}, ("retarget", "misrouted")),
    ({"verdict": "already_present", "quote": ""},
     ("needs-human-review", "already_present_rejected: already_present needs a verbatim quote")),
    ({"verdict": "already_present", "quote": "line one", "file_path": "{A}"}, ("stale", "already_present")),
]


@pytest.mark.parametrize("raw,expected", CASES)
def test_verdict_kind_to_status(tmp_path, monkeypatch, raw, expected):
    repo, doc_path = repo_with(tmp_path)
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(doc_path)])
    raw = {raw_key: (str(doc_path) if raw_value == "{A}" else raw_value) for raw_key, raw_value in raw.items()}
    monkeypatch.setattr(hr, "validate", lambda row: dict(raw, id=row["id"]))
    cl = {"id": "c1", "target": "demo", "learning_ids": ["L1"], "root_cause": "r", "fix": "f"}
    _, vs = run_stages(hr, cl, {"L1": ROW}, repo)
    assert [(verdict["verdict"], verdict["reason"]) for verdict in vs] == [expected]


def test_valid_with_candidate_path_is_handed_to_the_drafter(tmp_path, monkeypatch):
    repo, doc_path = repo_with(tmp_path)
    monkeypatch.setattr(hr, "type_paths", lambda slug, learning_type: [str(doc_path)])
    monkeypatch.setattr(hr, "validate", lambda row: {"id": row["id"], "verdict": "partial", "file_path": str(doc_path)})
    drafted = []
    monkeypatch.setattr(hr, "draft", lambda row, res, *extra_args: drafted.append((row["id"], res["file_path"])) or
                        '{"outcome": "cannot_do", "reason": "stop here"}')
    cl = {"id": "c1", "target": "demo", "learning_ids": ["L1"], "root_cause": "r", "fix": "f"}
    run_stages(hr, cl, {"L1": ROW}, repo)
    assert drafted == [("L1", str(doc_path.resolve()))]
