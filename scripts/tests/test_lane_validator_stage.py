"""Tests for validator_stage.py: the validator stage, which reads and writes no ledger rows."""
import importlib.util
import json
import os
import re
import shlex
import stat
import subprocess
import time
from pathlib import Path

import pytest

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("validator_stage_under_test", lane_dir / "validator_stage.py")
vs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vs)

ROW = {"id": "L1", "improves": "demo", "improves_type": "skill", "problem": "p", "lesson": "l", "fix": "f"}


def script(tmp_path, body):
    file_path = tmp_path / "claude"
    file_path.write_text("#!/bin/sh\n" + body)
    file_path.chmod(file_path.stat().st_mode | stat.S_IXUSR)
    return file_path


def repo_with(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    doc_path = repo / "a.md"
    doc_path.write_text("# A\nline one\n")
    for git_args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "."], ["commit", "-qm", "i"]):
        subprocess.run(["git", *git_args], cwd=repo, check=True)
    return repo, doc_path


# --- independence ----------------------------------------------------------------------------------------------------

def test_module_does_not_import_the_modules_that_go_away():
    code = [line for line in (lane_dir / "validator_stage.py").read_text().splitlines() if not line.lstrip().startswith("#")]
    text = "\n".join(code)
    for gone in ("headless_run", "cluster_target", "lane_select", "validate_run_file"):
        assert gone not in text


def test_module_never_writes_learnings():
    code = [line for line in (lane_dir / "validator_stage.py").read_text().splitlines() if not line.lstrip().startswith("#")]
    assert not any("update-learning" in line or "update_learning" in line for line in code)


# --- eligibility -----------------------------------------------------------------------------------------------------

def test_eligibility_filter():
    base = {"improves": "t", "confidence": "confirmed"}
    assert vs.is_eligible_row(base, "t")
    assert vs.is_eligible_row(dict(base, status="captured"), "t")
    assert not vs.is_eligible_row(dict(base, status="applied"), "t")
    assert not vs.is_eligible_row(dict(base, status="stale"), "t")
    assert not vs.is_eligible_row(dict(base, confidence="candidate"), "t")
    assert not vs.is_eligible_row(dict(base, improves=None), "None")
    assert not vs.is_eligible_row(base, "other")


def test_load_rows_only_confirmed_captured_for_the_target(tmp_path):
    base = {"improves": "t", "timestamp": "2026-01-01T00:00:00Z"}
    rows = [
        dict(base, id="a", confidence="confirmed", status="captured"),
        dict(base, id="b", confidence="candidate", status="captured"),
        dict(base, id="c", confidence="confirmed", status="applied"),
        dict(base, id="d", confidence="confirmed", improves="other"),
        dict(base, id="e", confidence="confirmed"),
    ]
    file_path = tmp_path / "l.jsonl"
    file_path.write_text("\n".join(json.dumps(learning_row) for learning_row in rows) + "\n{bad\n\n[1]\n")
    assert [row["id"] for row in vs.load_rows(file_path, "t")] == ["a", "e"]
    assert vs.load_rows(tmp_path / "missing.jsonl", "t") == []


# --- parse / fill / prompt -------------------------------------------------------------------------------------------

def test_parse_json_variants():
    assert vs.parse_json('{"a": 1}') == {"a": 1}
    assert vs.parse_json('Sure! here:\n{"id": "L1", "verdict": "valid"}\nbye') == {"id": "L1", "verdict": "valid"}
    assert vs.parse_json("no json here") == {}
    assert vs.parse_json("{not: json}") == {}


def test_validator_prompt_fully_filled():
    values = {field: "X" for field in ("id", "improves", "improves_type", "problem", "lesson", "fix")}
    values["path_candidates"] = "/p/a.md"
    values["requirements"] = "[]"
    filled = vs.fill(vs.VALIDATOR_PROMPT.read_text(), values)
    assert "/p/a.md" in filled
    assert not re.findall(r"\{[a-z_]+(?:\s[^{}\n]*)?\}", filled)
    assert "You are a learning validation agent" in vs.VALIDATOR_PROMPT.read_text()


def test_validate_fills_prompt_with_row_and_candidate_paths(monkeypatch):
    seen = []
    monkeypatch.setattr(vs, "type_paths", lambda slug, learning_type: ["/p/a.md"])
    monkeypatch.setattr(vs, "call_claude", lambda prompt, model, **kwargs: seen.append((prompt, model)) or '{"id": "L1", "verdict": "valid"}')
    vs.validate(dict(ROW, requirements=[{"requirement_id": "R1"}]))
    prompt, model = seen[0]
    assert model == vs.config.VALIDATOR_MODEL
    assert "/p/a.md" in prompt and "R1" in prompt


def test_type_paths_order_and_lane_target(tmp_path, monkeypatch):
    lane = tmp_path / "scripts" / "learnings-lane"
    lane.mkdir(parents=True)
    for file_name in ("lane_a.py", "lane_b.sh", "contract.json", "notes.txt"):
        (lane / file_name).write_text("x")
    (lane / "sub.py").mkdir()
    monkeypatch.setenv("LANE_SHARED_ROOT", str(tmp_path))
    got = vs.type_paths(vs.config.LANE_TARGET, vs.config.LANE_TARGET_TYPE)
    assert got == [str(lane / file_name_2) for file_name_2 in ("contract.json", "lane_a.py", "lane_b.sh")]
    assert vs.type_paths("tdd", "skill")[0] == str(tmp_path / "skills" / "tdd" / "SKILL.md")
    assert vs.type_paths("tdd", "contract")[0] == str(tmp_path / "contracts" / "tdd.json")


# --- 2 attempts on malformed validator output -----------------------------------------------------------------------

def test_validate_retries_then_succeeds(monkeypatch):
    outs = iter(["not json", '{"id": "L1", "verdict": "valid"}'])
    monkeypatch.setattr(vs, "call_claude", lambda *args, **kwargs: next(outs))
    assert vs.validate(ROW)["verdict"] == "valid"


def test_validate_persistent_malformed_raises_after_two_attempts(monkeypatch):
    calls = []
    monkeypatch.setattr(vs, "call_claude", lambda *args, **kwargs: calls.append(1) or "nope")
    with pytest.raises(vs.ClaudeCallError, match="malformed validator output"):
        vs.validate(ROW)
    assert vs.VALIDATE_ATTEMPTS == 2 and len(calls) == 2


def test_validate_wrong_id_or_no_verdict_counts_as_malformed(monkeypatch):
    for bad in ('{"id": "OTHER", "verdict": "valid"}', '{"id": "L1"}'):
        monkeypatch.setattr(vs, "call_claude", lambda *args, _b=bad, **kwargs: _b)
        with pytest.raises(vs.ClaudeCallError):
            vs.validate(ROW)


def test_validate_accepts_per_requirement_verdicts(monkeypatch):
    out = json.dumps({"id": "L1", "verdicts": [{"requirement_id": "R1", "verdict": "valid"}]})
    monkeypatch.setattr(vs, "call_claude", lambda *args, **kwargs: out)
    assert vs.validate(ROW)["verdicts"][0]["requirement_id"] == "R1"


# --- the claude call: restricted args, 600s timeout, killpg --------------------------------------------------------

def test_call_timeout_default_is_600_and_env_overrides(monkeypatch):
    monkeypatch.delenv("CLAUDE_CALL_TIMEOUT_S", raising=False)
    assert vs.CALL_TIMEOUT_S == 600 and vs.call_timeout() == 600
    monkeypatch.setenv("CLAUDE_CALL_TIMEOUT_S", "1.5")
    assert vs.call_timeout() == 1.5


def test_claude_call_uses_restricted_args_and_explicit_model(tmp_path, monkeypatch):
    log = tmp_path / "argv.log"
    stub = script(tmp_path, f'printf "%s\\n" "$@" > {log}\necho ok\n')
    monkeypatch.setenv("CLAUDE_BIN", str(stub))
    monkeypatch.delenv("LANE_COST_FILE", raising=False)
    assert vs.call_claude("the prompt", vs.config.VALIDATOR_MODEL).strip() == "ok"
    argv = log.read_text().splitlines()
    assert argv[:2] == ["-p", "the prompt"]
    assert argv[argv.index("--model") + 1] == vs.config.VALIDATOR_MODEL
    assert argv[argv.index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    denied = argv[argv.index("--disallowedTools") + 1].split(",")
    assert {"Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Task", "Agent"} <= set(denied)
    assert "--output-format" not in argv


def test_cost_tracking_asks_for_json_envelope_and_unwraps_it(tmp_path, monkeypatch):
    log = tmp_path / "argv.log"
    envelope = json.dumps({"type": "result", "result": "inner", "total_cost_usd": 0.5})
    stub = script(tmp_path, f"printf '%s\\n' \"$@\" > {log}\necho '{envelope}'\n")
    cost = tmp_path / "cost.jsonl"
    monkeypatch.setenv("CLAUDE_BIN", str(stub))
    monkeypatch.setenv("LANE_COST_FILE", str(cost))
    assert vs.call_claude("p", vs.config.VALIDATOR_MODEL) == "inner"
    assert "json" in log.read_text().splitlines()
    assert json.loads(cost.read_text())["usd"] == 0.5


def test_call_claude_raises_on_nonzero_exit(tmp_path, monkeypatch):
    bad = script(tmp_path, "echo partial\necho 'auth failed' >&2\nexit 3\n")
    monkeypatch.setenv("CLAUDE_BIN", str(bad))
    with pytest.raises(vs.ClaudeCallError, match="exited 3") as excinfo:
        vs.call_claude("hi", vs.config.DRAFTER_MODEL)
    assert "auth failed" in str(excinfo.value) and "partial" in str(excinfo.value)


def test_call_claude_raises_on_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_BIN", str(script(tmp_path, "sleep 5\n")))
    monkeypatch.setenv("CLAUDE_CALL_TIMEOUT_S", "0.2")
    with pytest.raises(vs.ClaudeCallError, match="timed out"):
        vs.call_claude("hi", vs.config.DRAFTER_MODEL)


def _assert_dies(pid):
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    os.kill(pid, 9)
    pytest.fail("grandchild survived the timeout")


def test_timeout_kills_the_whole_process_group(tmp_path, monkeypatch):
    pidfile = tmp_path / "child.pid"
    monkeypatch.setenv("CLAUDE_BIN", str(script(tmp_path, f"sleep 30 &\necho $! > {pidfile}\nwait\n")))
    monkeypatch.setenv("CLAUDE_CALL_TIMEOUT_S", "0.5")
    with pytest.raises(vs.ClaudeCallError, match="timed out after 0.5s"):
        vs.call_claude("hi", vs.config.VALIDATOR_MODEL)
    _assert_dies(int(pidfile.read_text()))


def test_shell_agent_raises_on_nonzero_exit_and_timeout(monkeypatch):
    with pytest.raises(vs.ClaudeCallError, match="exited 2"):
        vs.shell_agent("echo '{}'; exit 2")({})
    monkeypatch.setenv("CLAUDE_CALL_TIMEOUT_S", "0.2")
    with pytest.raises(vs.ClaudeCallError, match="timed out"):
        vs.shell_agent("sleep 5")({})


def test_shell_agent_passes_request_on_stdin_and_parses_json(monkeypatch):
    assert vs.shell_agent("cat")({"a": 1}) == {"a": 1}
    assert vs.shell_agent("echo not-json")({}) == {}


@pytest.mark.parametrize("answer", ['```json\n{"kind": "scope"}\n```', 'Here it is: {"kind": "scope"}'])
def test_shell_agent_reads_a_fenced_or_prefaced_json_answer(answer):
    assert vs.shell_agent(f"printf '%s' {shlex.quote(answer)}")({}) == {"kind": "scope"}


def test_shell_agent_timeout_kills_the_group(tmp_path, monkeypatch):
    pidfile = tmp_path / "child.pid"
    monkeypatch.setenv("CLAUDE_CALL_TIMEOUT_S", "0.5")
    with pytest.raises(vs.ClaudeCallError, match="timed out"):
        vs.shell_agent(f"sleep 30 & echo $! > {pidfile}; wait")({})
    _assert_dies(int(pidfile.read_text()))


# --- verdict kind to status ------------------------------------------------------------------------------------------

CASES = [
    ({"verdict": "no_longer_relevant", "reason": "gone"}, ("stale", "gone")),
    ({"verdict": "no_longer_relevant"}, ("stale", "no_longer_relevant")),
    ({"verdict": "valid"}, ("needs-human-review", "valid_without_file_path")),
    ({"verdict": "partial"}, ("needs-human-review", "partial_without_file_path")),
    ({"verdict": "invalid", "reason": "bad"}, ("invalid", "bad")),
    ({"verdict": "invalid"}, ("invalid", "invalid")),
    ({"verdict": "no_applicable_target"}, ("invalid", "no_applicable_target")),
    ({"verdict": "misrouted", "reason": "elsewhere"}, ("invalid", "elsewhere")),
    ({"verdict": "misrouted", "suggested_improves": "ci-fix"}, ("invalid", "misrouted")),
    ({"verdict": "misrouted", "suggested_improves": "x\n", "suggested_improves_type": "skill"}, ("invalid", "misrouted")),
    ({"verdict": "misrouted", "suggested_improves": "../x", "suggested_improves_type": "skill"}, ("invalid", "misrouted")),
    ({"verdict": "misrouted", "suggested_improves": "x", "suggested_improves_type": "skill"}, ("retarget", "misrouted")),
    ({"verdict": "already_present", "quote": ""},
     ("needs-human-review", "already_present_rejected: already_present needs a verbatim quote")),
    ({"verdict": "already_present", "quote": "not in file", "file_path": "{A}"},
     ("needs-human-review", "already_present_rejected: quote not found in {A}")),
    ({"verdict": "already_present", "quote": "line one", "file_path": "{A}"}, ("stale", "already_present")),
]


@pytest.mark.parametrize("raw,expected", CASES)
def test_verdict_kind_to_status(tmp_path, monkeypatch, raw, expected):
    repo, doc_path = repo_with(tmp_path)
    monkeypatch.setattr(vs, "type_paths", lambda slug, learning_type: [str(doc_path)])
    raw = {raw_key: (str(doc_path) if raw_value == "{A}" else raw_value) for raw_key, raw_value in raw.items()}
    verdicts, ready = vs.map_verdicts(ROW, dict(raw, id="L1"), repo)
    assert ready == []
    assert [(verdict["verdict"], verdict["reason"]) for verdict in verdicts] == [(expected[0], expected[1].replace("{A}", str(doc_path)))]
    assert verdicts[0]["learning_id"] == "L1" and "cluster_id" not in verdicts[0]


def test_misrouted_with_usable_target_carries_it_and_the_cluster_id(tmp_path, monkeypatch):
    repo, doc_path = repo_with(tmp_path)
    monkeypatch.setattr(vs, "type_paths", lambda slug, learning_type: [str(doc_path)])
    raw = {"id": "L1", "verdict": "misrouted", "reason": "about ci-fix", "file_path": str(doc_path),
           "suggested_improves": "ci-fix", "suggested_improves_type": "skill"}
    (verdict,), _ = vs.map_verdicts(ROW, raw, repo, cluster_id="c1")
    assert verdict == {"learning_id": "L1", "cluster_id": "c1", "verdict": "retarget", "reason": "about ci-fix",
                 "file_path": str(doc_path), "suggested_improves": "ci-fix", "suggested_improves_type": "skill"}


def test_valid_and_partial_with_candidate_path_are_ready_not_emitted(tmp_path, monkeypatch):
    repo, doc_path = repo_with(tmp_path)
    monkeypatch.setattr(vs, "type_paths", lambda slug, learning_type: [str(doc_path)])
    for kind in ("valid", "partial"):
        verdicts, ready = vs.map_verdicts(ROW, {"id": "L1", "verdict": kind, "file_path": str(doc_path)}, repo)
        assert verdicts == []
        assert [(row["id"], res["file_path"]) for row, res in ready] == [("L1", str(doc_path.resolve()))]


def test_path_outside_candidates_or_repo_is_draft_failed(tmp_path, monkeypatch):
    repo, doc_path = repo_with(tmp_path)
    other = tmp_path / "other.md"
    other.write_text("x\n")
    monkeypatch.setattr(vs, "type_paths", lambda slug, learning_type: [str(doc_path)])
    for bad in (str(other), "~/evil.md", str(repo / "nope.md")):
        verdicts, ready = vs.map_verdicts(ROW, {"id": "L1", "verdict": "valid", "file_path": bad}, repo)
        assert ready == []
        assert [(verdict["verdict"], verdict["reason"]) for verdict in verdicts] == [("draft-failed", "file_path_outside_worktree_or_candidates")]
    # a candidate that lives outside the repo is refused too
    verdicts, ready = vs.map_verdicts(ROW, {"id": "L1", "verdict": "valid", "file_path": str(doc_path)}, tmp_path / "elsewhere")
    assert ready == [] and verdicts[0]["verdict"] == "draft-failed"


def test_per_requirement_verdicts_keep_their_requirement_id(tmp_path, monkeypatch):
    repo, doc_path = repo_with(tmp_path)
    monkeypatch.setattr(vs, "type_paths", lambda slug, learning_type: [str(doc_path)])
    row = dict(ROW, requirements=[{"requirement_id": "R1"}, {"requirement_id": "R2"}])
    raw = {"id": "L1", "verdicts": [{"requirement_id": "R1", "verdict": "valid", "file_path": str(doc_path)},
                                    {"requirement_id": "R2", "verdict": "invalid", "reason": "no"}]}
    verdicts, ready = vs.map_verdicts(row, raw, repo)
    assert [(verdict["requirement_id"], verdict["verdict"]) for verdict in verdicts] == [("R2", "invalid")]
    assert [res["requirement_id"] for _, res in ready] == ["R1"]


def test_unknown_verdict_kind_raises_never_stale(tmp_path):
    repo, doc_path = repo_with(tmp_path)
    with pytest.raises(vs.requirement_verdicts.VerdictError, match="unknown verdict kind"):
        vs.map_verdicts(ROW, {"id": "L1", "verdict": "wat"}, repo)


def test_usable_retarget_rejects_trailing_newline_slug():
    ok = {"suggested_improves": "x", "suggested_improves_type": "skill"}
    assert vs.usable_retarget(ok)
    assert not vs.usable_retarget({**ok, "suggested_improves": "x\n"})
    assert not vs.usable_retarget({**ok, "suggested_improves_type": "nope"})


def test_repo_shared_root_uses_repo_checkout(tmp_path, monkeypatch):
    import subprocess
    import sys
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "learnings-lane"))
    import interactive_run
    import validator_stage
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "claude-code-shared").mkdir()
    monkeypatch.setenv("LANE_SHARED_ROOT", "x")
    monkeypatch.delenv("LANE_SHARED_ROOT")
    root = interactive_run.repo_shared_root(str(tmp_path))
    assert root == tmp_path.resolve()
    assert validator_stage.shared_root() == tmp_path.resolve() / "claude-code-shared"
    monkeypatch.setenv("LANE_SHARED_ROOT", "/elsewhere")
    interactive_run.repo_shared_root(str(tmp_path))
    assert str(validator_stage.shared_root()) == "/elsewhere"


def test_type_paths_rejects_traversal_slug():
    for bad in ("../settings", "a/b", "..", "a..b", "", None):
        assert vs.type_paths(bad, "process") == []
    assert vs.type_paths("ok-slug", "process")
    row = {"improves": "../settings", "improves_type": "process"}
    root = vs.shared_root()
    assert vs.contained_target(row, str(root / "settings.json"), root.parent) is None
