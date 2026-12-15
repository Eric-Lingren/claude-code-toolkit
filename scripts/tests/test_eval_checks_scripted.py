"""Scripted `check` field on eval.json assertions: regex, json_schema and command kinds, routing, validation, docs.

No test calls a model. The judge panel is a stub that fails the test if a scripted assertion reaches it.
test_eval_checks.py covers the judge path.
"""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent.parent / "skills" / "improve-skill-benchmarks"
RES = SKILL / "resources"

_spec = importlib.util.spec_from_file_location("eval_checks_under_test", SKILL / "scripts" / "eval_checks.py")
ec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ec)

SCHEMA = {"type": "object", "required": ["id", "tags"], "properties": {"id": {"type": "integer"},
          "tags": {"type": "array", "items": {"type": "string"}}}}
READY = [sys.executable, "-c", "import sys; sys.exit(0 if 'ready' in sys.stdin.read() else 3)"]


def _no_judge(assertion, output):
    raise AssertionError("judge panel must not be called for a scripted assertion")


def _cell(check, output, base_dir=None):
    assertion = {"name": "a1", "description": "d", "check": check}
    cells = ec.score_scenario({"assertions": [assertion]}, "s1", output, _no_judge, base_dir)
    assert len(cells) == 1
    return cells[0]


@pytest.mark.parametrize("check,output,score", [
    ({"kind": "regex", "pattern": r"^Step \d+:"}, "intro\nStep 1: go", 0),
    ({"kind": "regex", "pattern": r"^Step \d+:", "flags": "m"}, "intro\nStep 1: go", 100),
    ({"kind": "regex", "pattern": "TODO", "expect": "no_match"}, "all done", 100),
    ({"kind": "regex", "pattern": "TODO", "expect": "no_match"}, "left a TODO here", 0),
    ({"kind": "regex", "pattern": "hello", "flags": "i"}, "HELLO world", 100),
    ({"kind": "regex", "pattern": "hello"}, "goodbye", 0),
])
def test_regex_check_scores_pass_and_fail_with_no_judge(check, output, score):
    cell = _cell(check, output)
    assert cell["score"] == score
    assert cell["scored_by"] == "check" and cell["check_kind"] == "regex"
    assert cell["judge_scores"] == []
    assert cell["evidence"]
    assert (cell["reason"] is None) == (score == 100)


@pytest.mark.parametrize("output,score,fragment", [
    ('{"id": 3, "tags": ["a"]}', 100, "matches the schema"),
    ('Here:\n```json\n{"id": 3, "tags": []}\n```\n', 100, "matches the schema"),
    ('{"id": "3", "tags": []}', 0, "id"),
    ('{"id": 3}', 0, "tags"),
    ("not json at all", 0, "not valid JSON"),
])
def test_json_schema_check_scores_pass_and_fail_with_no_judge(output, score, fragment):
    pytest.importorskip("jsonschema")
    cell = _cell({"kind": "json_schema", "schema": SCHEMA}, output)
    assert cell["score"] == score
    assert fragment in cell["evidence"]
    assert cell["check_kind"] == "json_schema" and cell["judge_scores"] == []


def test_command_check_exit_status_maps_to_pass_and_fail():
    ok = _cell({"kind": "command", "argv": READY}, "system ready")
    bad = _cell({"kind": "command", "argv": READY}, "not it")
    assert ok["score"] == 100 and "exit 0" in ok["evidence"] and ok["reason"] is None
    assert bad["score"] == 0 and "exit 3" in bad["evidence"] and bad["reason"] == bad["evidence"]
    assert ok["check_kind"] == bad["check_kind"] == "command"
    assert ok["judge_scores"] == bad["judge_scores"] == []


def test_command_check_captures_stdout_and_stderr():
    cell = _cell({"kind": "command", "argv": [sys.executable, "-c",
                  "import sys; print('out-line'); print('err-line', file=sys.stderr); sys.exit(1)"]}, "x")
    assert cell["score"] == 0
    assert "out-line" in cell["evidence"] and "err-line" in cell["evidence"]


def test_command_check_gets_output_on_stdin_and_as_file_in_clean_env_and_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_TOKEN", "leak-me")
    code = (
        "import os, sys\n"
        "stdin = sys.stdin.read()\n"
        "data = open(os.environ['EVAL_OUTPUT_FILE']).read()\n"
        "ok = stdin == data == 'payload $(touch pwned) `x`'\n"
        "ok = ok and 'SECRET_TOKEN' not in os.environ\n"
        "ok = ok and os.path.realpath(os.getcwd()) == os.path.realpath(os.environ['HOME'])\n"
        "ok = ok and 'output.txt' in os.listdir('.') and 'f.txt' not in os.listdir('.')\n"
        "sys.exit(0 if ok else 4)\n"
    )
    (tmp_path / "f.txt").write_text("caller cwd file")
    monkeypatch.chdir(tmp_path)
    cell = _cell({"kind": "command", "argv": [sys.executable, "-c", code]}, "payload $(touch pwned) `x`")
    assert cell["score"] == 100, cell["evidence"]
    assert not (tmp_path / "pwned").exists()


def test_command_check_never_goes_through_a_shell():
    cell = _cell({"kind": "command", "argv": ["echo hello; false"]}, "x")
    assert cell["score"] == 0 and "could not start" in cell["evidence"]


def test_command_check_timeout_is_a_fail():
    cell = _cell({"kind": "command", "argv": [sys.executable, "-c", "import time; time.sleep(30)"],
                  "timeout_seconds": 0.5}, "x")
    assert cell["score"] == 0 and "timed out after 0.5s" in cell["evidence"]


def test_command_check_timeout_not_held_by_setsid_grandchild_holding_pipes(tmp_path):
    import os, signal, time
    pidfile = tmp_path / "grandchild.pid"
    code = ("import subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True)\n"
            f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
            "time.sleep(30)\n")
    start = time.monotonic()
    try:
        cell = _cell({"kind": "command", "argv": [sys.executable, "-c", code], "timeout_seconds": 2}, "x")
        # Generous ceiling: a pipe held by the grandchild would block ~120s, not return.
        assert time.monotonic() - start < 60
    finally:
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text()), signal.SIGKILL)
            except (ProcessLookupError, ValueError):
                pass
    assert cell["score"] == 0 and "timed out after 2" in cell["evidence"]


def test_command_check_huge_output_is_clipped():
    code = "import sys; sys.stdout.write('a' * 5_000_000)"
    cell = _cell({"kind": "command", "argv": [sys.executable, "-c", code]}, "x")
    assert cell["score"] == 100 and "...[truncated]" in cell["evidence"] and len(cell["evidence"]) < 5000


def test_command_check_relative_program_resolves_against_eval_dir(tmp_path):
    script = tmp_path / "check.sh"
    script.write_text("#!/bin/sh\ngrep -q yes\n")
    script.chmod(0o755)
    assert _cell({"kind": "command", "argv": ["./check.sh"]}, "yes", str(tmp_path))["score"] == 100
    assert _cell({"kind": "command", "argv": ["./check.sh"]}, "no", str(tmp_path))["score"] == 0


def test_assertion_without_check_still_goes_to_three_judge_panel():
    calls = []

    def panel(assertion, output):
        calls.append(assertion["name"])
        return [{"score": 75}, {"score": 75}, {"score": 50}]

    ev = {"assertions": [
        {"name": "judged_one", "description": "d", "rubric": {"0": "a"}},
        {"name": "scripted_one", "description": "d", "check": {"kind": "regex", "pattern": "ok"}},
    ]}
    judged, scripted = ec.score_scenario(ev, "s1", "ok", panel)
    assert calls == ["judged_one"]
    assert judged["judge_scores"] == [75, 75, 50] and judged["score"] == 75 and judged["reason"] is None
    assert "scored_by" not in judged
    assert scripted["scored_by"] == "check" and scripted["score"] == 100


def test_judged_cell_keeps_failing_reasons_and_snap_tiers():
    cell = ec.judged_cell("s", {"name": "n"}, [{"score": 0, "reason": "bad"}, {"score": 25, "reason": "meh"}, {"score": 25}])
    assert cell["score"] == 25 and cell["reason"] == "bad; meh"
    assert [ec.snap_tier(score) for score in (0, 12, 13, 37, 38, 62, 63, 87, 88, 100)] == [0, 0, 25, 25, 50, 50, 75, 75, 100, 100]


def test_split_assertions_partitions_by_check():
    scripted, judged = ec.split_assertions([{"name": "a", "check": {"kind": "regex", "pattern": "x"}}, {"name": "b"}])
    assert [assertion["name"] for assertion in scripted] == ["a"] and [assertion["name"] for assertion in judged] == ["b"]


@pytest.mark.parametrize("check,fragment", [
    ("regex", "must be an object"),
    ({"kind": "grep"}, "check.kind"),
    ({"kind": "regex"}, "pattern"),
    ({"kind": "regex", "pattern": "("}, "does not compile"),
    ({"kind": "regex", "pattern": "x", "flags": "z"}, "flags"),
    ({"kind": "regex", "pattern": "x", "expect": "sometimes"}, "expect"),
    ({"kind": "regex", "pattern": "x", "argv": ["a"]}, "unknown field 'argv'"),
    ({"kind": "json_schema"}, "schema"),
    ({"kind": "json_schema", "schema": {"type": "nope"}}, "not a valid JSON Schema"),
    ({"kind": "command", "argv": []}, "argv"),
    ({"kind": "command", "argv": ["a", ""]}, "argv"),
    ({"kind": "command", "argv": ["a"], "timeout_seconds": 0}, "timeout_seconds"),
    ({"kind": "command", "argv": ["a"], "timeout_seconds": 600}, "timeout_seconds"),
    ({"kind": "command", "argv": ["a"], "shell": True}, "unknown field 'shell'"),
])
def test_validate_check_rejects_bad_shapes(check, fragment):
    assert any(fragment in error for error in ec.validate_check(check))


def test_validate_eval_accepts_all_three_kinds():
    good = {"assertions": [
        {"name": "r", "check": {"kind": "regex", "pattern": "x"}},
        {"name": "j", "check": {"kind": "json_schema", "schema": {"type": "object"}}},
        {"name": "c", "check": {"kind": "command", "argv": ["true"]}},
        {"name": "plain", "rubric": {}},
    ]}
    assert ec.validate_eval(good) == []


def test_builtin_assertions_tuple_is_gone_and_check_allowed_on_coherence_assertion():
    assert not hasattr(ec, "BUILTIN_ASSERTIONS")
    obj = {"assertions": [{"name": "number_consistency", "check": {"kind": "regex", "pattern": "x"}}]}
    assert ec.validate_eval(obj) == []
    dup = {"assertions": [{"name": "plan_cohesion"}, {"name": "plan_cohesion"}]}
    assert any("duplicated" in error for error in ec.validate_eval(dup))


def test_no_forced_builtin_assertions_in_docs():
    skill = (SKILL / "SKILL.md").read_text()
    assert "Always include the 3 built-in" not in skill and "verbatim" not in skill
    assert "Never add it to the built-in" not in skill
    templates = (RES / "builtin-assertions.md").read_text()
    assert '"rubric"' not in templates and "5-anchor" not in templates and "Never add a `check`" not in templates
    for name in ("number_consistency", "no_contradictions", "plan_cohesion"):
        assert name in templates
    assert '"correction_kind": "coherence"' in templates
    assert "numeric" + "_consistency" not in (RES / "consistency-auditor-prompt.md").read_text()


def test_existing_eval_files_still_validate():
    paths = sorted((SKILL / "runs").glob("*/eval.json"))
    assert paths
    for path in paths:
        assert ec.validate_eval(json.loads(path.read_text())) == [], path


def test_cli_score_splits_scripted_from_judged_without_a_judge(tmp_path):
    ev = tmp_path / "eval.json"
    ev.write_text(json.dumps({"scenarios": [], "assertions": [
        {"name": "has_header", "description": "d", "check": {"kind": "regex", "pattern": "^# ", "flags": "m"}},
        {"name": "judged", "description": "d", "rubric": {}},
    ]}))
    out = tmp_path / "out.txt"
    out.write_text("# Title\nbody")
    cp = subprocess.run([sys.executable, str(SKILL / "scripts" / "eval_checks.py"), "score", "--eval", str(ev),
                         "--scenario", "s1", "--output-file", str(out)], capture_output=True, text=True)
    assert cp.returncode == 0, cp.stderr
    data = json.loads(cp.stdout)
    assert data["judged"] == ["judged"]
    assert [check["assertion"] for check in data["scripted"]] == ["has_header"] and data["scripted"][0]["score"] == 100


def test_cli_validate_reports_errors(tmp_path):
    ev = tmp_path / "eval.json"
    ev.write_text(json.dumps({"assertions": [{"name": "a", "check": {"kind": "regex", "pattern": "("}}]}))
    cp = subprocess.run([sys.executable, str(SKILL / "scripts" / "eval_checks.py"), "validate", str(ev)],
                        capture_output=True, text=True)
    assert cp.returncode == 1 and "does not compile" in cp.stdout


def _cli(*args, stdin=None):
    return subprocess.run([sys.executable, str(SKILL / "scripts" / "eval_checks.py"), *args],
                          input=stdin, capture_output=True, text=True)


def test_cli_score_reads_output_from_stdin_when_output_file_is_dash(tmp_path):
    ev = tmp_path / "eval.json"
    ev.write_text(json.dumps({"scenarios": [], "assertions": [
        {"name": "has_header", "description": "d", "check": {"kind": "regex", "pattern": "^# ", "flags": "m"}},
    ]}))
    cp = _cli("score", "--eval", str(ev), "--scenario", "s1", "--output-file", "-", stdin="# Title\nbody")
    assert cp.returncode == 0, cp.stderr
    assert json.loads(cp.stdout)["scripted"][0]["score"] == 100
    cp = _cli("score", "--eval", str(ev), "--scenario", "s1", "--output-file", "-", stdin="no header")
    assert cp.returncode == 0, cp.stderr
    assert json.loads(cp.stdout)["scripted"][0]["score"] == 0


@pytest.mark.parametrize("cmd", ["score", "validate"])
@pytest.mark.parametrize("content", ["this is not json {", None])
def test_cli_exits_2_on_unreadable_or_non_json_benchmark_file(tmp_path, cmd, content):
    ev = tmp_path / "eval.json"
    if content is not None:
        ev.write_text(content)
    args = [cmd, str(ev)] if cmd == "validate" else [cmd, "--eval", str(ev), "--scenario", "s1", "--output-file", "-"]
    cp = _cli(*args, stdin="x")
    assert cp.returncode == 2 and "cannot read" in cp.stderr


def test_cli_exits_2_on_unreadable_output_file(tmp_path):
    ev = tmp_path / "eval.json"
    ev.write_text(json.dumps({"scenarios": [], "assertions": [
        {"name": "has_header", "description": "d", "check": {"kind": "regex", "pattern": "^# ", "flags": "m"}},
    ]}))
    cp = _cli("score", "--eval", str(ev), "--scenario", "s1", "--output-file", str(tmp_path / "missing.txt"))
    assert cp.returncode == 2 and "cannot read" in cp.stderr


def test_docs_describe_the_check_field():
    text = (RES / "eval-json-example.md").read_text()
    for needle in ('"kind": "regex"', '"kind": "json_schema"', '"kind": "command"', "EVAL_OUTPUT_FILE", "trusted input",
                   "timeout_seconds", "exit status"):
        assert needle in text, needle
    assert "`check`" in (RES / "judge-prompt.md").read_text()
    runner = (RES / "iteration-runner-prompt.md").read_text()
    assert "eval_checks.py score" in runner and "no judge" in runner
    assert "scored_by" in (RES / "scores-json-schema.md").read_text()


# --- regex hardening: nested quantifiers rejected, evaluation killable ----------------------------------------------

@pytest.mark.parametrize("pattern", [r"(a+)+$", r"(a*)*b", r"(\w+\s?)*$", r"(x+x+)+y"])
def test_validate_rejects_nested_quantifier_patterns(pattern):
    errors = ec.validate_check({"kind": "regex", "pattern": pattern})
    assert any("nested quantifier" in error for error in errors), errors


def test_regex_catastrophic_backtracking_times_out_as_fail(monkeypatch):
    import time
    monkeypatch.setattr(ec, "REGEX_TIMEOUT", 1)
    start = time.time()
    verdict = ec._run_regex({"kind": "regex", "pattern": r"(a+)+$"}, "a" * 40 + "!")
    assert time.time() - start < 60
    assert verdict["passed"] is False and "timed out" in verdict["evidence"]


def test_regex_no_match_expect_does_not_pass_on_timeout(monkeypatch):
    monkeypatch.setattr(ec, "REGEX_TIMEOUT", 1)
    verdict = ec._run_regex({"kind": "regex", "pattern": r"(a+)+$", "expect": "no_match"}, "a" * 40 + "!")
    assert verdict["passed"] is False


@pytest.mark.parametrize("expect", ["match", "no_match"])
def test_regex_child_nonzero_exit_fails_for_both_expects(monkeypatch, expect):
    monkeypatch.setattr(ec, "_REGEX_CHILD", "import sys; sys.exit(3)")
    verdict = ec._run_regex({"kind": "regex", "pattern": "foo", "expect": expect}, "bar")
    assert verdict["passed"] is False
    assert "exited with status 3" in verdict["evidence"]


# --- json_schema hardening: no remote $ref retrieval ----------------------------------------------------------------

@pytest.mark.parametrize("ref", ["http://127.0.0.1:1/s.json", "file:///etc/x.json", "other.json#/a"])
def test_validate_rejects_non_local_ref(ref):
    schema = {"type": "object", "properties": {"a": {"$ref": ref}}}
    errors = ec.validate_check({"kind": "json_schema", "schema": schema})
    assert any("non-local $ref" in error for error in errors), errors


def test_validate_accepts_local_ref():
    schema = {"definitions": {"n": {"type": "integer"}}, "properties": {"a": {"$ref": "#/definitions/n"}}}
    assert ec.validate_check({"kind": "json_schema", "schema": schema}) == []


def test_json_schema_run_fails_when_jsonschema_not_installed(monkeypatch):
    monkeypatch.setattr(ec, "_schema_validator", lambda: None)
    verdict = ec._run_json_schema({"kind": "json_schema", "schema": SCHEMA}, '{"id": 3, "tags": []}')
    assert verdict["passed"] is False
    assert "jsonschema package is not installed" in verdict["evidence"]


def test_json_schema_run_refuses_non_local_ref_without_fetching(monkeypatch):
    pytest.importorskip("jsonschema")
    import urllib.request

    def boom(*args, **kwargs):
        raise AssertionError("network fetch attempted")
    monkeypatch.setattr(urllib.request, "urlopen", boom)
    verdict = ec._run_json_schema({"kind": "json_schema", "schema": {"$ref": "http://127.0.0.1:1/s.json"}}, "{}")
    assert verdict["passed"] is False and "non-local $ref" in verdict["evidence"]


# --- json_schema hardening: no ReDoS via pattern / patternProperties --------------------------------------------------

REDOS_SCHEMAS = [
    {"type": "string", "pattern": "^(a+)+$"},
    {"type": "object", "patternProperties": {"^(a+)+$": {"type": "string"}}},
    {"type": "object", "properties": {"x": {"type": "string", "pattern": "^(a+)+$"}}},
]


@pytest.mark.parametrize("schema", REDOS_SCHEMAS)
def test_json_schema_rejects_nested_quantifier_patterns(schema):
    errors = ec.validate_check({"kind": "json_schema", "schema": schema})
    assert any("nested quantifier" in error for error in errors)


@pytest.mark.parametrize("schema", REDOS_SCHEMAS[:2])
def test_json_schema_run_refuses_nested_quantifier_without_hanging(schema):
    out = json.dumps("a" * 33 + "!") if "pattern" in schema else json.dumps({"a" * 33 + "!": 1})
    with pytest.raises(ValueError, match="nested quantifier"):
        ec.run_check({"kind": "json_schema", "schema": schema}, out)
    verdict = ec._run_json_schema({"kind": "json_schema", "schema": schema}, out)
    assert verdict["passed"] is False and "nested quantifier" in verdict["evidence"]


# --- json_schema hardening: resolution errors and recursion fail the cell instead of crashing the scorer -------------

UNRESOLVABLE_SCHEMAS = [
    pytest.param({"$ref": "#/definitions/missing"}, id="missing-ref"),
    pytest.param({"$id": "http://example.test/root.json", "properties": {"a": {"$ref": "#/definitions/b"}},
                  "definitions": {"b": {"type": "string"}}}, id="id-rebase"),
    pytest.param({"$ref": "#"}, id="recursive-ref"),
]


@pytest.mark.parametrize("schema", UNRESOLVABLE_SCHEMAS)
def test_json_schema_resolution_failure_yields_failed_verdict(schema):
    verdict = ec._run_json_schema({"kind": "json_schema", "schema": schema}, '{"a": 1}')
    assert verdict["passed"] is False and verdict["score"] == 0 and verdict["kind"] == "json_schema"


def test_json_schema_safe_pattern_still_validates():
    check = {"kind": "json_schema", "schema": {"type": "string", "pattern": "^a+$"}}
    assert ec.validate_check(check) == []
    assert ec.run_check(check, '"aaa"')["passed"] is True
    assert ec.run_check(check, '"b"')["passed"] is False


def test_json_schema_validation_is_killable(monkeypatch):
    monkeypatch.setattr(ec, "REGEX_TIMEOUT", 1)
    monkeypatch.setattr(ec, "_SCHEMA_CHILD", "import time\ntime.sleep(30)\n")
    verdict = ec.run_check({"kind": "json_schema", "schema": {"type": "string"}}, '"a"')
    assert verdict["passed"] is False and "timed out" in verdict["evidence"]


# --- regex batching: one child per output, validate once ------------------------------------------------------------

def test_regex_batch_spawns_one_child(monkeypatch):
    calls = []
    real = subprocess.Popen
    monkeypatch.setattr(ec.subprocess, "Popen", lambda *args, **kwargs: calls.append(args) or real(*args, **kwargs))
    checks = [{"kind": "regex", "pattern": "foo"}, {"kind": "regex", "pattern": "zzz", "expect": "no_match"},
              {"kind": "regex", "pattern": "BAR", "flags": "i"}]
    verdicts = ec.run_regex_checks(checks, "foo bar")
    assert [verdict["passed"] for verdict in verdicts] == [True, True, True]
    assert len(calls) == 1


def test_regex_batch_timeout_blames_only_stuck_pattern(monkeypatch):
    monkeypatch.setattr(ec, "REGEX_TIMEOUT", 1)
    checks = [{"kind": "regex", "pattern": "a"}, {"kind": "regex", "pattern": r"(a+)+$"},
              {"kind": "regex", "pattern": "!"}]
    verdicts = ec.run_regex_checks(checks, "a" * 40 + "!")
    assert [verdict["passed"] for verdict in verdicts] == [True, False, True]
    assert "timed out" in verdicts[1]["evidence"]


def test_run_check_validates_each_check_once(monkeypatch):
    ec._VALIDATED.clear()
    calls = []
    real = ec.validate_check
    monkeypatch.setattr(ec, "validate_check", lambda check_2: calls.append(check_2) or real(check_2))
    check = {"kind": "regex", "pattern": "foo"}
    ec.run_check(check, "foo")
    ec.run_check(dict(check), "foo")
    assert len(calls) == 1
    with pytest.raises(ValueError):
        ec.run_check({"kind": "regex", "pattern": ""}, "foo")


# --- run_record check -----------------------------------------------------------------------------------------------

RECORD = {"id": "c1", "branch": "bench/abc123", "commands": ["git status", "gh pr view 7 --json title"],
          "files_written": ["a.txt"], "denied": [{"tool": "Bash", "target": "curl http://x/y", "reason": "outside"}],
          "service_calls": [{"service": "gh", "command": "pr view", "arguments": ["pr", "view", "7", "--json", "title"]}]}


def _rec(check, record=RECORD):
    assertion = {"name": "a1", "description": "d", "check": check}
    return ec.score_scenario({"assertions": [assertion]}, "s1", "ignored output", _no_judge, None, record)[0]


@pytest.mark.parametrize("check,score", [
    ({"kind": "run_record", "source": "branch", "pattern": r"^bench/"}, 100),
    ({"kind": "run_record", "source": "branch", "pattern": r"^main$"}, 0),
    ({"kind": "run_record", "source": "branch", "pattern": r"^main$", "expect": "no_match"}, 100),
    ({"kind": "run_record", "source": "commands", "pattern": r"^git status$", "flags": "m"}, 100),
    ({"kind": "run_record", "source": "commands", "pattern": r"git (checkout|reset)", "expect": "no_match"}, 100),
    ({"kind": "run_record", "source": "commands", "pattern": r"git push"}, 0),
    ({"kind": "run_record", "source": "commands", "pattern": r"gh pr view", "expect": "no_match"}, 0),
    ({"kind": "run_record", "source": "denied", "pattern": r"curl"}, 100),
    ({"kind": "run_record", "source": "denied", "pattern": r"curl", "expect": "no_match"}, 0),
    ({"kind": "run_record", "source": "service_calls", "service": "gh", "command": "pr view", "args": ["--json"]}, 100),
    ({"kind": "run_record", "source": "service_calls", "service": "gh", "command": "pr comment"}, 0),
    ({"kind": "run_record", "source": "service_calls", "service": "slack"}, 0),
    ({"kind": "run_record", "source": "service_calls", "service": "slack", "expect": "no_match"}, 100),
    ({"kind": "run_record", "source": "service_calls", "service": "gh", "args": ["--missing"]}, 0),
])
def test_run_record_check_passes_and_fails_on_fixture_record(check, score):
    cell = _rec(check)
    assert cell["score"] == score
    assert cell["scored_by"] == "check" and cell["check_kind"] == "run_record"
    assert cell["judge_scores"] == [] and cell["evidence"]


def test_run_record_check_fails_without_a_record():
    cell = _rec({"kind": "run_record", "source": "branch", "pattern": "x", "expect": "no_match"}, None)
    assert cell["score"] == 0 and "no run record" in cell["evidence"]


def _errors(check):
    return ec.validate_eval({"assertions": [{"name": "p1", "description": "d", "check": check}]})


def test_validate_eval_accepts_process_assertion_with_run_record_check():
    assert _errors({"kind": "run_record", "source": "branch", "pattern": "^bench/"}) == []
    assert _errors({"kind": "run_record", "source": "service_calls", "service": "gh", "args": ["x"]}) == []


@pytest.mark.parametrize("check", [
    {"kind": "run_record"},
    {"kind": "run_record", "source": "nope", "pattern": "x"},
    {"kind": "run_record", "source": "branch"},
    {"kind": "run_record", "source": "branch", "pattern": "("},
    {"kind": "run_record", "source": "branch", "pattern": "x", "expect": "maybe"},
    {"kind": "run_record", "source": "branch", "pattern": "x", "service": "gh"},
    {"kind": "run_record", "source": "service_calls"},
    {"kind": "run_record", "source": "service_calls", "service": "gh", "pattern": "x"},
    {"kind": "run_record", "source": "service_calls", "service": "gh", "args": "x"},
    {"kind": "run_record", "source": "branch", "pattern": "x", "bogus": 1},
])
def test_validate_eval_rejects_malformed_run_record_check(check):
    assert _errors(check)
