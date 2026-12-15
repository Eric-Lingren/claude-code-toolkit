"""case_runner: runs a case against a skill at a git ref with a fake claude binary. No model is called."""
import importlib.util
import io
import json
import stat
import subprocess
from pathlib import Path

import pytest

d = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("case_runner_t", d / "case_runner.py")
cr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cr)

FAKE = '''#!/usr/bin/env python3
import json, os, sys
prompt = sys.stdin.read()
if os.environ.get("FAKE_MODE") == "crash" and "You are a judge" not in prompt:
    sys.stderr.write("Traceback: skill blew up")
    sys.exit(1)
if os.environ.get("FAKE_MODE") == "judge_garbage" and "You are a judge" in prompt:
    print(json.dumps({"result": "not json at all", "usage": {}, "total_cost_usd": 0.0}))
    sys.exit(0)
if os.environ.get("FAKE_MODE") == "judge_garbage_once" and "You are a judge" in prompt:
    try:
        os.close(os.open(os.environ["FAKE_FLAG"], os.O_CREAT | os.O_EXCL))
        print(json.dumps({"result": "not json at all", "usage": {}, "total_cost_usd": 0.0}))
        sys.exit(0)
    except FileExistsError:
        pass
log = os.environ.get("FAKE_LOG")
if log:
    open(log, "a").write(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), "files": sorted(os.listdir("."))}) + "\\n")
if "You are a judge" in prompt:
    text = json.dumps({"pass": "ANSWER-GOOD" in prompt})
else:
    text = "ANSWER-GOOD" if "FIXED RULE" in prompt else "ANSWER-BAD"
print(json.dumps({"result": text, "usage": {"input_tokens": 1, "output_tokens": 1}, "total_cost_usd": 0.0}))
'''


def run(*a, cwd):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    sk = r / "claude-code-shared" / "skills" / "fx"
    sk.mkdir(parents=True)
    run("git", "init", "-q", cwd=r)
    run("git", "config", "user.email", "t@t", cwd=r)
    run("git", "config", "user.name", "t", cwd=r)
    (sk / "SKILL.md").write_text("old rule")
    run("git", "add", ".", cwd=r)
    run("git", "commit", "-qm", "one", cwd=r)
    (sk / "SKILL.md").write_text("FIXED RULE")
    run("git", "commit", "-qam", "two", cwd=r)
    return r


@pytest.fixture
def claude(tmp_path):
    p = tmp_path / "fakeclaude"
    p.write_text(FAKE)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


CASE = {"scenario": {"name": "s1", "prompt": "do the thing", "context": "ctx", "correction_kind": "grounding",
                     "source_id": "g1", "held_out": False, "retired": False},
        "assertions": [{"name": "good_answer", "description": "Answer is good.", "scope": "test_case", "scenario": "s1",
                        "correction_kind": "grounding", "correction_ids": ["L1"]},
                       {"name": "scripted_good", "description": "Has the good marker.", "scope": "test_case", "scenario": "s1",
                        "correction_kind": "grounding", "correction_ids": ["L1"],
                        "check": {"kind": "regex", "pattern": "ANSWER-GOOD", "expect": "match"}}]}


def test_fails_before_passes_after(repo, claude, tmp_path):
    assert cr.run_case("fx", CASE, "HEAD^", repo, claude, 30, tmp_path) is False
    assert cr.run_case("fx", CASE, "HEAD", repo, claude, 30, tmp_path) is True


def test_working_tree_untouched(repo, claude, tmp_path):
    before = (repo / "claude-code-shared/skills/fx/SKILL.md").read_text()
    cr.run_case("fx", CASE, "HEAD^", repo, claude, 30, tmp_path)
    assert (repo / "claude-code-shared/skills/fx/SKILL.md").read_text() == before
    assert subprocess.run(["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True).stdout == ""


def test_simulator_dir_holds_skill_md_only_and_uses_benchmark_args(repo, claude, tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    cr.run_case("fx", CASE, "HEAD", repo, claude, 30, tmp_path)
    runs = [json.loads(line) for line in log.read_text().splitlines()]
    sim = [r for r in runs if r["files"] == ["SKILL.md"]]
    assert sim and all("--allowedTools" in r["args"] for r in sim)
    assert len([r for r in runs if r["files"] == []]) == 3  # one judged assertion, 3 votes


def test_unknown_ref_gives_no_verdict(repo, claude, tmp_path):
    with pytest.raises(cr.RunnerError):
        cr.run_case("fx", CASE, "deadbeef", repo, claude, 30, tmp_path)


def test_cli_prints_passed(repo, claude, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"case": CASE, "ref": "HEAD"})))
    assert cr.main(["--skill", "fx", "--repo", str(repo), "--claude", claude, "--work-dir", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out) == {"passed": True}


def test_cli_error_exit_2(repo, claude, tmp_path, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"case": CASE, "ref": "nope"})))
    assert cr.main(["--skill", "fx", "--repo", str(repo), "--claude", claude]) == 2


def test_judge_callable_two_of_three(claude, tmp_path):
    judge = cr.judge_callable(claude, 30, tmp_path)
    assert judge("in", "ANSWER-GOOD", "Is good") is True
    assert judge("in", "ANSWER-BAD", "Is good") is False


def test_run_doc_returns_cases(repo, claude, tmp_path):
    doc = {"scenarios": [CASE["scenario"]], "assertions": CASE["assertions"]}
    out = cr.run_doc("fx", doc, repo, claude, 30, work_dir=tmp_path)
    assert out["cases"][0]["id"] == "s1" and "ANSWER-GOOD" in out["cases"][0]["output"]


def _set(monkeypatch, name, value):
    """Patch a config setting in every module copy case_runner reaches (its own and lane_benchmark's)."""
    for mod in (cr.config, cr.lane_benchmark.config):
        monkeypatch.setattr(mod, name, value)


def _models_by_role(log):
    runs = [json.loads(line) for line in log.read_text().splitlines()]
    pick = lambda r: r["args"][r["args"].index("--model") + 1]  # noqa: E731
    return ({pick(r) for r in runs if r["files"] == ["SKILL.md"]}, {pick(r) for r in runs if r["files"] == []})


def test_judge_runs_use_judge_model_and_simulator_uses_benchmark_model(repo, claude, tmp_path, monkeypatch):
    log = tmp_path / "log.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    _set(monkeypatch, "BENCHMARK_MODEL", "sim-model")
    _set(monkeypatch, "BENCHMARK_JUDGE_MODEL", "judge-model")
    cr.run_case("fx", CASE, "HEAD", repo, claude, 30, tmp_path)
    assert _models_by_role(log) == ({"sim-model"}, {"judge-model"})


def test_changing_one_setting_changes_only_that_step(repo, claude, tmp_path, monkeypatch):
    _set(monkeypatch, "BENCHMARK_MODEL", "sim-model")
    _set(monkeypatch, "BENCHMARK_JUDGE_MODEL", "judge-a")
    log1, log2 = tmp_path / "l1.jsonl", tmp_path / "l2.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log1))
    cr.run_case("fx", CASE, "HEAD", repo, claude, 30, tmp_path)
    _set(monkeypatch, "BENCHMARK_JUDGE_MODEL", "judge-b")
    monkeypatch.setenv("FAKE_LOG", str(log2))
    cr.run_case("fx", CASE, "HEAD", repo, claude, 30, tmp_path)
    assert _models_by_role(log1) == ({"sim-model"}, {"judge-a"})
    assert _models_by_role(log2) == ({"sim-model"}, {"judge-b"})


def test_usage_log_records_model_for_every_call(repo, claude, tmp_path, monkeypatch):
    usage = tmp_path / "usage.jsonl"
    monkeypatch.setenv(cr.USAGE_LOG_ENV, str(usage))
    _set(monkeypatch, "BENCHMARK_MODEL", "sim-model")
    _set(monkeypatch, "BENCHMARK_JUDGE_MODEL", "judge-model")
    cr.run_case("fx", CASE, "HEAD", repo, claude, 30, tmp_path)
    recs = [json.loads(line) for line in usage.read_text().splitlines()]
    assert sorted(r["model"] for r in recs) == ["judge-model"] * 3 + ["sim-model"]


def test_lane_cost_records_model(tmp_path, monkeypatch):
    lc = cr.load_module("lane_cost_t", cr.HERE / "lane_cost.py")
    path = tmp_path / "cost.jsonl"
    monkeypatch.setenv(lc.COST_FILE_ENV, str(path))
    lc.unwrap(json.dumps({"type": "result", "result": "x", "total_cost_usd": 0.5}), "sonnet")
    assert json.loads(path.read_text()) == {"usd": 0.5, "model": "sonnet"}


def test_role_agent_model_follows_its_own_setting(monkeypatch):
    mg = cr.load_module("mistake_grouping_t", cr.HERE / "mistake_grouping.py")
    monkeypatch.setattr(mg.config, "MISTAKE_GROUPER_MODEL", "g-model")
    monkeypatch.setattr(mg.config, "MISTAKE_CHECKER_MODEL", "c-model")
    seen = []
    monkeypatch.setattr(mg.validator_stage, "shell_agent", lambda cmd: seen.append(mg.validator_stage.model_in(cmd)))
    mg.make_agents()
    assert seen == ["g-model", "c-model"]
    monkeypatch.setattr(mg.config, "MISTAKE_CHECKER_MODEL", "c2")
    seen.clear()
    mg.make_agents()
    assert seen == ["g-model", "c2"]


def _cli(monkeypatch, repo, claude, tmp_path, ref="HEAD", extra=()):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"case": CASE, "ref": ref})))
    return cr.main(["--skill", "fx", "--repo", str(repo), "--claude", claude, "--work-dir", str(tmp_path), *extra])


def test_skill_crash_is_passed_false_exit_0(repo, claude, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "crash")
    assert _cli(monkeypatch, repo, claude, tmp_path) == 0
    assert json.loads(capsys.readouterr().out) == {"passed": False}


def test_skill_crash_text_in_run_record(repo, claude, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "crash")
    runs = tmp_path / "runs"
    assert _cli(monkeypatch, repo, claude, tmp_path, extra=("--run-dir", str(runs))) == 0
    rec = json.loads((runs / "cases" / "s1.run.json").read_text())
    assert "skill blew up" in rec["error"] and rec["ref"] == "HEAD"


def test_missing_ref_still_exit_2(repo, claude, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "crash")
    assert _cli(monkeypatch, repo, claude, tmp_path, ref="nope") == 2
    assert capsys.readouterr().out == ""


def test_unfinished_judge_vote_still_exit_2(repo, claude, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_MODE", "judge_garbage")
    assert _cli(monkeypatch, repo, claude, tmp_path) == 2
    assert capsys.readouterr().out == ""


def test_missing_claude_binary_exit_2_not_a_crash(repo, tmp_path, monkeypatch, capsys):
    assert _cli(monkeypatch, repo, str(tmp_path / "no-such-claude"), tmp_path) == 2
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("mode", ["", "judge_garbage"])
def test_judge_callable_keeps_its_usage_lines(claude, tmp_path, monkeypatch, mode):
    usage = tmp_path / "usage.jsonl"
    monkeypatch.setenv(cr.USAGE_LOG_ENV, str(usage))
    monkeypatch.setenv("FAKE_MODE", mode)
    judge = cr.judge_callable(claude, 30, tmp_path)
    if mode:
        with pytest.raises(cr.RunnerError):
            judge("in", "ANSWER-GOOD", "Is good")
    else:
        assert judge("in", "ANSWER-GOOD", "Is good") is True
    recs = [json.loads(line) for line in usage.read_text().splitlines()]
    # An unreadable vote is run once more, and the retry's usage is kept too.
    expected = ["v0", "v0", "v1", "v1", "v2", "v2"] if mode else ["v0", "v1", "v2"]
    assert sorted(r["id"] for r in recs) == expected


def test_run_dir_keeps_each_gate_run_with_outputs_and_votes(repo, claude, tmp_path):
    run_dir = tmp_path / "runs"
    cr.run_case("fx", CASE, "HEAD^", repo, claude, 30, tmp_path, run_dir)
    cr.run_case("fx", CASE, "HEAD", repo, claude, 30, tmp_path, run_dir)
    kept = sorted((run_dir / "gate").glob("s1@*.json"))
    assert len(kept) == 2
    records = [json.loads(p.read_text()) for p in kept]
    by_pass = {r["passed"]: r for r in records}
    assert set(by_pass) == {True, False}
    assert by_pass[False]["output"] == "ANSWER-BAD"
    good = [a for a in by_pass[True]["assertions"] if a["assertion"] == "Answer is good."][0]
    assert good["votes"] and all(good["votes"])
    assert all(r["ref"] for r in records)


def test_no_run_dir_keeps_nothing(repo, claude, tmp_path):
    cr.run_case("fx", CASE, "HEAD", repo, claude, 30, tmp_path)
    assert not (tmp_path / "gate").exists()


def test_one_unreadable_judge_vote_is_retried_in_calibration(claude, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "judge_garbage_once")
    monkeypatch.setenv("FAKE_FLAG", str(tmp_path / "garbage-sent"))
    judge = cr.judge_callable(claude, 30, tmp_path)
    assert judge("in", "ANSWER-GOOD", "Is good") is True
    assert (tmp_path / "garbage-sent").exists()


def test_one_unreadable_judge_vote_is_retried_in_a_gate_run(repo, claude, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "judge_garbage_once")
    monkeypatch.setenv("FAKE_FLAG", str(tmp_path / "garbage-sent"))
    assert cr.run_case("fx", CASE, "HEAD", repo, claude, 30, tmp_path) is True
    assert (tmp_path / "garbage-sent").exists()
