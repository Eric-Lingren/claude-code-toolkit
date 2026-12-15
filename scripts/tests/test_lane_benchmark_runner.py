"""lane_benchmark.default_runner against a tmp git repo and a stub CLAUDE_BIN (no model call).

Covers worktree add, the simulator and judge claude calls, the scripted score (never a model-written one), an
incomplete run, a bad rev, a failing claude, and worktree cleanup.
"""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

LANE = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, LANE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lb = _load("lane_benchmark_runner_under_test", "lane_benchmark.py")

# Two test cases; one scripted assertion (regex "ok").
SPEC = {"scenarios": [{"name": "one", "prompt": "p1"}, {"name": "two", "prompt": "p2"}],
        "assertions": [{"name": "has_ok", "description": "d", "correction_kind": None,
                        "check": {"kind": "regex", "pattern": "ok"}}]}


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    _git(repo_dir, "init", "-q")
    _git(repo_dir, "config", "user.email", "t@example.com")
    _git(repo_dir, "config", "user.name", "t")
    (repo_dir / "f.txt").write_text("x")
    skill_dir = repo_dir / "claude-code-shared" / "skills" / "alpha"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# alpha skill")
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-q", "-m", "init")
    definition = tmp_path / "eval.json"
    definition.write_text(json.dumps(SPEC))
    monkeypatch.setattr(lb, "eval_path", lambda skill: definition)
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(lb.tempfile, "tempdir", str(tmp_path / "tmp"))
    return repo_dir


def _stub(tmp_path, monkeypatch, result="ok", code=0, raw=None):
    """A claude stand-in printing claude's JSON output (a result text and usage); records cwd, args and listing."""
    body = raw if raw is not None else json.dumps({"result": result, "usage": {}, "total_cost_usd": 0})
    stub_path = tmp_path / "claude-stub"
    stub_path.write_text(f"#!/bin/sh\npwd > \"{tmp_path}/cwd.txt\"\necho \"$@\" > \"{tmp_path}/args.txt\"\n"
                         f"ls -a > \"{tmp_path}/ls.txt\"\ncat > /dev/null\ncat <<'END'\n{body}\nEND\nexit {code}\n")
    stub_path.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(stub_path))


def _no_leftovers(repo, tmp_path):
    assert list((tmp_path / "tmp").iterdir()) == []
    assert "/wt" not in _git(repo, "worktree", "list")


def test_score_is_computed_by_script_and_worktree_cleaned(repo, tmp_path, monkeypatch):
    _stub(tmp_path, monkeypatch, "ok")
    assert lb.default_runner(str(repo))("alpha", "HEAD") == 100
    sim_cwd = (tmp_path / "cwd.txt").read_text().strip()
    assert sim_cwd.endswith("/sim-cwd") and "bench-" in sim_cwd
    _no_leftovers(repo, tmp_path)


def test_a_score_line_written_by_the_model_is_ignored(repo, tmp_path, monkeypatch):
    _stub(tmp_path, monkeypatch, "no match here\nSCORE: 100")
    assert lb.default_runner(str(repo))("alpha", "HEAD") == 0
    _no_leftovers(repo, tmp_path)


def test_judged_assertion_takes_two_of_three_votes(repo, tmp_path, monkeypatch):
    spec = {"scenarios": [{"name": "one", "prompt": "p"}], "assertions": [{"name": "a", "description": "d"}]}
    (tmp_path / "eval.json").write_text(json.dumps(spec))
    _stub(tmp_path, monkeypatch, '{"pass": true}')
    assert lb.default_runner(str(repo))("alpha", "HEAD") == 100
    _stub(tmp_path, monkeypatch, '{"pass": false, "reason": "no"}')
    assert lb.default_runner(str(repo))("alpha", "HEAD") == 0


def test_incomplete_run_raises_and_cleans_up(repo, tmp_path, monkeypatch):
    _stub(tmp_path, monkeypatch, raw="not json")
    with pytest.raises(RuntimeError, match="incomplete, 0 of 2 test cases"):
        lb.default_runner(str(repo))("alpha", "HEAD")
    _no_leftovers(repo, tmp_path)


def test_nonzero_claude_exit_is_an_incomplete_run(repo, tmp_path, monkeypatch):
    _stub(tmp_path, monkeypatch, code=3)
    with pytest.raises(RuntimeError, match="incomplete"):
        lb.default_runner(str(repo))("alpha", "HEAD")
    _no_leftovers(repo, tmp_path)


def test_bad_rev_raises_worktree_add_error(repo, tmp_path, monkeypatch):
    _stub(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match="git worktree add"):
        lb.default_runner(str(repo))("alpha", "no-such-rev")
    _no_leftovers(repo, tmp_path)


def test_benchmark_deny_list_blocks_mcp_write_tools_and_agent():
    cfg = _load("config_under_test_bench", "config.py")
    args = cfg.BENCHMARK_CLAUDE_ARGS
    denied = set(args[args.index("--disallowedTools") + 1].split(","))
    allowed = set(args[args.index("--allowedTools") + 1].split(","))
    assert {"Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "mcp__*"} <= denied
    assert {"Agent", "Task"} <= denied and not ({"Agent", "Task"} & allowed)
    assert args[args.index("--permission-mode") + 1] == "dontAsk"


def test_claude_runs_with_the_benchmark_model_and_tool_deny_list(repo, tmp_path, monkeypatch):
    _stub(tmp_path, monkeypatch)
    lb.default_runner(str(repo))("alpha", "HEAD")
    args = (tmp_path / "args.txt").read_text()
    assert "--model" in args and "--disallowedTools" in args and "--permission-mode dontAsk" in args


def test_checked_in_claude_config_stripped_before_claude_runs(repo, tmp_path, monkeypatch):
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.json").write_text("{}")
    (repo / ".mcp.json").write_text("{}")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "cfg")
    _stub(tmp_path, monkeypatch)
    assert lb.default_runner(repo)("alpha", "HEAD") == 100
    listing = (tmp_path / "ls.txt").read_text().split()
    assert ".claude" not in listing and ".mcp.json" not in listing


def test_definition_pin_is_the_one_that_is_scored(repo, tmp_path, monkeypatch):
    pinned = tmp_path / "pinned-eval.json"
    pinned.write_text(json.dumps({"scenarios": [{"name": "only", "prompt": "p"}], "assertions": SPEC["assertions"]}))
    _stub(tmp_path, monkeypatch, "ok")
    assert lb.default_runner(str(repo), eval_file=pinned)("alpha", "HEAD") == 100
    # one case saved for the pinned definition: the sim dir would hold 1 case, not the checkout's 2
    _stub(tmp_path, monkeypatch, raw="not json")
    with pytest.raises(RuntimeError, match="of 1 test cases"):
        lb.default_runner(str(repo), eval_file=pinned)("alpha", "HEAD")


def test_definition_pin_missing_returns_none_without_model_call(repo, tmp_path, monkeypatch):
    _stub(tmp_path, monkeypatch)
    assert lb.default_runner(str(repo), eval_file=tmp_path / "gone.json")("alpha", "HEAD") is None
    assert not (tmp_path / "cwd.txt").exists()


def test_claude_config_stripping_is_lane_benchmarks_own_helper():
    assert lb.strip_claude_config.__module__ == lb.__name__
    assert not hasattr(lb, "replay_review")


def test_strip_claude_config_removes_dir_file_and_symlink(tmp_path):
    wt = tmp_path / "wt"
    (wt / ".claude").mkdir(parents=True)
    (wt / ".claude" / "settings.json").write_text("{}")
    (wt / ".mcp.json").write_text("{}")
    (wt / "keep.txt").write_text("x")
    lb.strip_claude_config(wt)
    assert sorted(path.name for path in wt.iterdir()) == ["keep.txt"]
    (wt / ".claude").symlink_to(tmp_path)
    lb.strip_claude_config(wt)
    assert not (wt / ".claude").is_symlink()
    assert tmp_path.is_dir()  # the link was removed, its target was not followed


def test_strip_claude_config_is_a_no_op_without_config(tmp_path):
    lb.strip_claude_config(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_strip_claude_config_raises_when_it_cannot_remove(tmp_path, monkeypatch):
    (tmp_path / ".mcp.json").write_text("{}")
    monkeypatch.setattr(Path, "unlink", lambda self, *args, **kwargs: None)
    with pytest.raises(RuntimeError, match="could not remove checkout-supplied .mcp.json"):
        lb.strip_claude_config(tmp_path)


def _logging_stub(tmp_path, monkeypatch, result):
    """A claude stand-in that appends one line per call: cwd, args, and the files in that cwd."""
    log = tmp_path / "calls.log"
    stub_path = tmp_path / "claude-stub-log"
    body = json.dumps({"result": result, "usage": {}, "total_cost_usd": 0})
    stub_path.write_text(f"#!/bin/sh\necho \"$(pwd)|$*|$(ls -A | tr '\\n' ',')\" >> \"{log}\"\n"
                         f"cat > /dev/null\ncat <<'END'\n{body}\nEND\n")
    stub_path.chmod(0o755)
    monkeypatch.setenv("CLAUDE_BIN", str(stub_path))
    return log


def test_simulator_cwd_holds_only_skill_md_and_judge_cwd_is_empty_with_no_tools(repo, tmp_path, monkeypatch):
    (repo / "claude-code-shared" / "skills" / "alpha" / "learnings.md").write_text("secret learning")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "learnings")
    spec = {"scenarios": [{"name": "one", "prompt": "p"}], "assertions": [{"name": "a", "description": "d"}]}
    (tmp_path / "eval.json").write_text(json.dumps(spec))
    log = _logging_stub(tmp_path, monkeypatch, '{"pass": true}')
    assert lb.default_runner(str(repo))("alpha", "HEAD") == 100
    calls = [line.split("|") for line in log.read_text().splitlines()]
    sims = [c for c in calls if c[0].endswith("/sim-cwd")]
    judges = [c for c in calls if c[0].endswith("/judge-cwd")]
    assert len(sims) == 1 and len(judges) == lb.JUDGE_VOTES and len(calls) == len(sims) + len(judges)
    assert sims[0][2] == "SKILL.md,"
    assert "--allowedTools Read,Grep,Glob" in sims[0][1]
    for call in judges:
        assert call[2] == ""
        assert "--allowedTools" not in call[1]
        denied = call[1].split("--disallowedTools ")[1].split(" ")[0].split(",")
        assert {"Read", "Grep", "Glob", "Bash", "Write", "Edit"} <= set(denied)
        assert "--permission-mode dontAsk" in call[1]


def test_judge_deny_list_covers_every_tool_the_simulator_may_use():
    cfg = _load("config_under_test_judge", "config.py")
    args = cfg.BENCHMARK_JUDGE_CLAUDE_ARGS
    denied = set(args[args.index("--disallowedTools") + 1].split(","))
    sim_args = cfg.BENCHMARK_CLAUDE_ARGS
    sim_denied = set(sim_args[sim_args.index("--disallowedTools") + 1].split(","))
    sim_allowed = set(sim_args[sim_args.index("--allowedTools") + 1].split(","))
    assert sim_denied | sim_allowed <= denied
    assert "--allowedTools" not in args


# --- full-workflow args behind the subagent safety record (ADR-0010) -------------------------------------------
sc = _load("subagent_safety_check_runner_under_test", "subagent_safety_check.py")


def _write_record(state, result="pass", args=None):
    rec = {"result": result, "model": "haiku", "args": sc.sandbox_args("haiku") if args is None else args}
    (state / sc.config.SUBAGENT_SAFETY_RECORD_FILE).write_text(json.dumps(rec))


def _split(args, flag):
    return set(args[args.index(flag) + 1].split(","))


def test_full_workflow_run_refuses_without_a_passing_record(tmp_path):
    with pytest.raises(sc.SafetyRecordError, match="no subagent safety record"):
        sc.full_workflow_args(tmp_path)
    _write_record(tmp_path, result="fail")
    with pytest.raises(sc.SafetyRecordError, match="not pass"):
        sc.full_workflow_args(tmp_path)


def test_full_workflow_run_with_a_passing_record_allows_agent(tmp_path):
    _write_record(tmp_path)
    args = sc.full_workflow_args(tmp_path)
    allowed, denied = _split(args, "--allowedTools"), _split(args, "--disallowedTools")
    assert {"Agent", "Task", "Bash", "Edit", "Write"} <= allowed
    assert not ({"Agent", "Task", "Bash", "Edit", "Write"} & denied)
    assert "mcp__*" in denied
    assert args[args.index("--permission-mode") + 1] == "dontAsk"


def test_changed_args_make_the_record_stale(tmp_path, monkeypatch):
    _write_record(tmp_path)
    assert sc.full_workflow_args(tmp_path)
    monkeypatch.setattr(sc.config, "BENCHMARK_CLAUDE_ARGS",
                        [*sc.config.BENCHMARK_CLAUDE_ARGS, "--max-turns", "5"])
    with pytest.raises(sc.SafetyRecordError, match="stale"):
        sc.full_workflow_args(tmp_path)


def test_base_benchmark_args_still_deny_agent():
    args = sc.config.BENCHMARK_CLAUDE_ARGS
    assert {"Agent", "Task"} <= _split(args, "--disallowedTools")
