"""Benchmark reminders: merged learning PRs into scorable skills with no score are listed in the post-merge digest and
nudged at session start until each is scored; a score drop of 5 or more prints the revert command and never runs it.

Nothing here runs a model, gh or the real benchmark. The state dir is the per-test LANE_STATE_DIR (conftest)."""
import importlib.util
import json
import os
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

from test_lane_benchmark import Runner, pr, run

SHARED = Path(__file__).resolve().parent.parent.parent
LANE = SHARED / "scripts" / "learnings-lane"
HOOK = SHARED / "hooks" / "benchmark-reminder.sh"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_reminder_test", LANE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ls = _load("lane_status")
lb = _load("lane_benchmark")

STUBS = ("run-tasks", "run-task-followups", "tasks-to-linear")


def change_record(number, skill, kind="skill"):
    return {"change_id": f"chg-{number:012x}", "lane": "learnings", "kind": kind, "merged_sha": f"{number:040x}",
            "target_repo": "o/r", "touched_units": [f"{kind}:{skill}"], "source_refs": [f"pr:{number}", "l-1"]}


def make_repo(tmp_path, records):
    repo = tmp_path / "repo"
    folder = repo / "attribution" / "change-records"
    folder.mkdir(parents=True)
    for rec in records:
        (folder / f"{rec['change_id']}.json").write_text(json.dumps(rec))
    return repo


def write_bench(prs):
    state = Path(ls.config.state_dir())
    state.mkdir(parents=True, exist_ok=True)
    (state / ls.config.BENCHMARK_FILE).write_text(json.dumps({"prs": prs}))


def scored(number, skill, before=70, after=72):
    return {"pr": number, "status": "scored", "target": skill, "before": before, "after": after,
            "delta": after - before, "dropped": after - before <= -5}


# --- which skills are scorable -----------------------------------------------------------------------------------

def make_evals(tmp_path, counts):
    """A shared-root stand-in with one eval.json per {skill: scenario count}; None writes no file."""
    root = tmp_path / "shared"
    for skill, count in counts.items():
        if count is None:
            continue
        folder = root / "skills" / "improve-skill-benchmarks" / "runs" / skill
        folder.mkdir(parents=True)
        (folder / "eval.json").write_text(json.dumps({"scenarios": [{"name": f"s{i}"} for i in range(count)]}))
    return root


def test_a_skill_is_scorable_at_five_scenarios_and_not_at_four(tmp_path):
    root = make_evals(tmp_path, {"five": 5, "four": 4, "many": 9})
    assert ls.config.MIN_SCORABLE_SCENARIOS == 5
    assert ls.config.scorable("five", root) and ls.config.scorable("many", root)
    assert not ls.config.scorable("four", root)


def test_a_skill_with_no_eval_json_is_not_scorable(tmp_path):
    root = make_evals(tmp_path, {"other": 5, "bare": None})
    assert not ls.config.scorable("bare", root)
    assert not ls.config.scorable("never-heard-of-it", root)


@pytest.mark.parametrize("text", ["{not json", "[]", '{"scenarios": 5}', '{"no": "scenarios"}'])
def test_a_malformed_eval_json_is_not_scorable(tmp_path, text):
    root = make_evals(tmp_path, {"bad": 5})
    (root / "skills" / "improve-skill-benchmarks" / "runs" / "bad" / "eval.json").write_text(text)
    assert not ls.config.scorable("bad", root)


@pytest.mark.parametrize("name", ["", ".", "..", "../x", "a/b", None])
def test_a_name_that_is_not_a_plain_skill_directory_is_not_scorable(tmp_path, name):
    assert not ls.config.scorable(name, make_evals(tmp_path, {"x": 5}))


@pytest.mark.parametrize("stub", STUBS)
def test_the_one_scenario_stub_skills_are_not_scorable(stub):
    # the real stub eval.json files, read from the live checkout
    assert lb.eval_path(stub).is_file()
    assert not ls.config.scorable(stub)


def test_real_skills_with_five_or_more_scenarios_are_scorable():
    for skill in ("to-tasks", "grill-me", "tdd"):
        assert ls.config.scorable(skill)


def test_a_skill_whose_eval_json_grows_to_five_scenarios_becomes_scorable(tmp_path):
    root = make_evals(tmp_path, {"grows": 4})
    assert not ls.config.scorable("grows", root)
    path = root / "skills" / "improve-skill-benchmarks" / "runs" / "grows" / "eval.json"
    path.write_text(json.dumps({"scenarios": [{}] * 5}))
    assert ls.config.scorable("grows", root)


def test_lane_status_applies_the_rule_to_a_change_record(monkeypatch, tmp_path):
    root = make_evals(tmp_path, {"five": 5, "four": 4})
    monkeypatch.setattr(ls, "SHARED_ROOT", root)
    assert ls.scorable_target(change_record(1, "five")) == "five"
    assert ls.scorable_target(change_record(2, "four")) is None
    assert ls.scorable_target(change_record(3, "absent")) is None


# --- post-merge digest -------------------------------------------------------------------------------------------

def test_digest_lists_an_unscored_pr_into_to_tasks_but_not_one_into_run_tasks():
    records = [change_record(20, "to-tasks"), change_record(21, "run-tasks"), change_record(22, "ci-fix"),
               change_record(23, "to-tasks", kind="script")]
    metrics = ls.benchmark_metrics({}, records)
    assert metrics["not_scored"] == [20] and metrics["not_scored_targets"] == {20: "to-tasks"}
    assert ls.render_benchmarks(metrics) == "benchmarks: 0 scored, 1 merged not yet scored (#20 to-tasks)"


@pytest.mark.parametrize("stub", STUBS)
def test_each_stub_skill_is_left_out_of_the_digest_reminder(stub):
    assert ls.benchmark_metrics({}, [change_record(5, stub)])["not_scored"] == []


def test_digest_drops_a_pr_once_it_has_a_score_or_an_unscored_entry():
    records = [change_record(20, "to-tasks"), change_record(21, "tdd"), change_record(22, "to-tasks")]
    bench = {"20": scored(20, "to-tasks"), "21": {"pr": 21, "status": "unscored", "target": "tdd"}}
    assert ls.benchmark_metrics(bench, records)["not_scored"] == [22]
    bench["22"] = {"pr": 22, "status": "error", "target": "to-tasks", "attempts": 1}  # failed run: still owed
    assert ls.benchmark_metrics(bench, records)["not_scored"] == [22]


def test_the_metrics_line_carries_no_reminder(tmp_path):
    repo = make_repo(tmp_path, [change_record(20, "to-seed"), change_record(21, "run-tasks")])
    learnings = repo / "claude-code-shared" / "learnings"
    learnings.mkdir(parents=True)
    (learnings / "unified-learnings.jsonl").write_text("")
    line = ls.metrics_line(repo, learnings_dir=learnings, state=tmp_path / "state", now="t")
    assert line == "metrics: applied 0, verified 0, recurred 0"


# --- session-start line ------------------------------------------------------------------------------------------

def test_session_line_prints_while_unscored_prs_exist_and_nothing_once_each_is_scored(tmp_path):
    repo = make_repo(tmp_path, [change_record(20, "to-tasks"), change_record(21, "tdd"), change_record(22, "run-tasks")])
    line = ls.session_line(repo)
    assert line.count("\n") == 0 and "2 merged learning PR(s)" in line and "#20 to-tasks" in line and "#21 tdd" in line
    assert "run-tasks" not in line and "lane_benchmark.py score" in line
    write_bench({"20": scored(20, "to-tasks")})
    assert "1 merged learning PR(s)" in ls.session_line(repo) and "#20" not in ls.session_line(repo)
    write_bench({"20": scored(20, "to-tasks"), "21": scored(21, "tdd")})
    assert ls.session_line(repo) == ""


def test_hook_script_prints_the_line_then_nothing_after_scoring(tmp_path):
    # the real repo has no unscored scorable PR, so drive the same entry point the hook uses with a fixture repo
    repo = make_repo(tmp_path, [change_record(20, "to-tasks")])
    cmd = ["python3", str(LANE / "lane_status.py"), "--session-line", "--repo", str(repo)]
    first = subprocess.run(cmd, capture_output=True, text=True)
    assert first.returncode == 0 and "#20 to-tasks" in first.stdout
    write_bench({"20": scored(20, "to-tasks")})
    second = subprocess.run(cmd, capture_output=True, text=True)
    assert second.returncode == 0 and second.stdout == "" and second.stderr == ""


def fixture_hook(tmp_path, records=()):
    """Copy the hook and lane scripts into a fixture tree so the hook's REPO (HERE/../..) is the fixture, not the live checkout."""
    root = tmp_path / "hookroot"
    (root / "claude-code-shared" / "hooks").mkdir(parents=True)
    shutil.copy(HOOK, root / "claude-code-shared" / "hooks" / HOOK.name)
    shutil.copytree(SHARED / "scripts", root / "claude-code-shared" / "scripts",
                    ignore=shutil.ignore_patterns("__pycache__", "tests"))
    folder = root / "attribution" / "change-records"
    folder.mkdir(parents=True)
    for rec in records:
        (folder / f"{rec['change_id']}.json").write_text(json.dumps(rec))
    return root / "claude-code-shared" / "hooks" / HOOK.name, folder


def test_hook_script_is_silent_and_exits_zero_with_nothing_to_report(tmp_path):
    hook, _ = fixture_hook(tmp_path)
    result = subprocess.run(["bash", str(hook)], capture_output=True, text=True, env=dict(os.environ))
    assert result.returncode == 0 and result.stdout == "" and result.stderr == ""


def _run_hook(hook, env):
    return subprocess.run(["bash", str(hook)], capture_output=True, text=True, env=env)


def test_hook_stamp_is_written_when_quiet_and_not_when_there_is_a_reminder(tmp_path):
    state = Path(ls.config.state_dir())
    state.mkdir(parents=True, exist_ok=True)
    stamp = state / "stamp.ok"
    quiet = make_repo(tmp_path, [change_record(20, "run-tasks")])
    cmd = ["python3", str(LANE / "lane_status.py"), "--session-line", "--quiet-stamp", str(stamp), "--repo"]
    out = subprocess.run(cmd + [str(quiet)], capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout == "" and stamp.exists()
    stamp.unlink()
    noisy = make_repo(tmp_path / "n", [change_record(20, "to-tasks")])
    out = subprocess.run(cmd + [str(noisy)], capture_output=True, text=True)
    assert "#20 to-tasks" in out.stdout and not stamp.exists()
    err = subprocess.run(cmd + [str(tmp_path / "missing")], capture_output=True, text=True)
    assert err.returncode == 0 and err.stdout == ""


def test_hook_skips_python_while_stamp_is_fresh_and_reruns_when_an_input_changes(tmp_path):
    state = Path(ls.config.state_dir())
    state.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    hook, records = fixture_hook(tmp_path)
    lane = hook.parent.parent / "scripts" / "learnings-lane"
    first = _run_hook(hook, env)
    assert first.returncode == 0 and first.stdout == ""
    stamp = state / "benchmark-reminder.ok"
    assert stamp.exists()
    newest = max(path.stat().st_mtime for path in [records, *records.glob("chg-*.json"), *lane.glob("*.py")])
    assert stamp.stat().st_mtime >= newest
    # a stale stamp (older than the inputs) forces a real run, which refreshes it
    os.utime(stamp, (newest - 100, newest - 100))
    second = _run_hook(hook, env)
    assert second.returncode == 0 and second.stdout == "" and stamp.stat().st_mtime > newest - 100
    # a fresh stamp short-circuits in the shell: a python3 shim that records any call must never run, stamp untouched
    marker = tmp_path / "python-ran"
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "python3").write_text(f'#!/bin/sh\ntouch "{marker}"\n')
    (shim / "python3").chmod(0o755)
    fresh_mtime = stamp.stat().st_mtime_ns
    third = _run_hook(hook, {**env, "PATH": f"{shim}{os.pathsep}{env['PATH']}"})
    assert third.returncode == 0 and third.stdout == ""
    assert not marker.exists() and stamp.stat().st_mtime_ns == fresh_mtime


def _shim_env(tmp_path):
    marker = tmp_path / "python-ran"
    shim = tmp_path / "shim"
    shim.mkdir()
    (shim / "python3").write_text(f'#!/bin/sh\ntouch "{marker}"\n')
    (shim / "python3").chmod(0o755)
    env = dict(os.environ)
    return marker, {**env, "PATH": f"{shim}{os.pathsep}{env['PATH']}"}


def _fresh_stamp_setup(tmp_path):
    """Fixture hook with a stamp newer than every input; returns hook, stamp, state, records, lane, base time."""
    state = Path(ls.config.state_dir())
    state.mkdir(parents=True, exist_ok=True)
    hook, records = fixture_hook(tmp_path, [change_record(20, "run-tasks")])
    lane = hook.parent.parent / "scripts" / "learnings-lane"
    base = 1_700_000_000
    for path in [records, lane, *records.glob("chg-*.json"), *lane.glob("*.py")]:
        os.utime(path, (base, base))
    for name in ("benchmarks.json", "eval-eligibility.json", "compaction-proposals.json"):
        (state / name).write_text("{}")
        os.utime(state / name, (base, base))
    stamp = state / "benchmark-reminder.ok"
    stamp.write_text("")
    os.utime(stamp, (base + 100, base + 100))
    return hook, stamp, state, records, lane, base


TRIGGERS = ("records-dir", "chg-record", "benchmarks.json", "eval-eligibility.json", "compaction-proposals.json", "lane-py")


@pytest.mark.parametrize("trigger", TRIGGERS)
def test_hook_reruns_python_when_only_this_one_input_is_newer_than_the_stamp(tmp_path, trigger):
    hook, stamp, state, records, lane, base = _fresh_stamp_setup(tmp_path)
    target = {"records-dir": records, "chg-record": next(records.glob("chg-*.json")),
              "benchmarks.json": state / "benchmarks.json", "eval-eligibility.json": state / "eval-eligibility.json",
              "compaction-proposals.json": state / "compaction-proposals.json",
              "lane-py": next(lane.glob("*.py"))}[trigger]
    os.utime(target, (base + 200, base + 200))
    marker, env = _shim_env(tmp_path)
    result = _run_hook(hook, env)
    assert result.returncode == 0 and marker.exists(), f"{trigger} did not re-fire the hook"


def test_hook_stays_silent_without_python_when_nothing_is_newer_or_only_a_non_trigger_file_is(tmp_path):
    hook, stamp, state, records, lane, base = _fresh_stamp_setup(tmp_path)
    marker, env = _shim_env(tmp_path)
    assert _run_hook(hook, env).returncode == 0 and not marker.exists()
    for other in (records / "notes.txt", state / "other.json", lane / "notes.txt"):
        other.write_text("x")
        os.utime(other, (base + 200, base + 200))
    for folder in (records, lane):  # a created file bumps its folder; keep folders older than the stamp
        os.utime(folder, (base, base))
    result = _run_hook(hook, env)
    assert result.returncode == 0 and result.stdout == "" and not marker.exists()


def _corrupt_benchmark_file():
    state = Path(ls.config.state_dir())
    state.mkdir(parents=True, exist_ok=True)
    (state / ls.config.BENCHMARK_FILE).write_text("{not json")


def test_session_line_is_silent_for_a_missing_repo(tmp_path, capsys):
    _corrupt_benchmark_file()
    assert ls.main(["--session-line", "--repo", str(tmp_path / "missing")]) == 0
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""


def test_session_line_with_unreadable_benchmark_json_still_prints_the_reminder(tmp_path, capsys):
    # unreadable benchmark file reads as "nothing scored", so the reminder prints rather than silence
    _corrupt_benchmark_file()
    repo = make_repo(tmp_path, [change_record(20, "to-tasks")])
    assert ls.main(["--session-line", "--repo", str(repo)]) == 0
    out = capsys.readouterr()
    assert out.err == "" and out.out.count("\n") == 1 and "#20 to-tasks" in out.out


def test_session_line_raising_internally_prints_nothing(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(ls, "session_line", lambda repo: (_ for _ in ()).throw(RuntimeError("boom")))
    assert ls.main(["--session-line", "--repo", str(tmp_path)]) == 0
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""


def test_session_line_never_touches_the_network_or_a_subprocess(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, [change_record(20, "to-tasks")])

    def boom(*args, **kwargs):
        raise AssertionError("session line must not use the network or run a command")
    monkeypatch.setattr(socket, "socket", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    assert "#20 to-tasks" in ls.session_line(repo)


def test_session_start_hook_is_wired_in_the_settings_source():
    settings = json.loads((SHARED / "settings.json").read_text())
    commands = [hook["command"] for group in settings["hooks"]["SessionStart"] for hook in group["hooks"]]
    assert 'bash "$HOME/.claude-code-shared/hooks/benchmark-reminder.sh"' in commands
    assert HOOK.is_file() and os.access(HOOK, os.X_OK)


# --- score drop: revert command printed, never executed ----------------------------------------------------------

def test_a_drop_of_five_points_prints_the_revert_command_and_does_not_run_it(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("a revert command must never be executed")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(os, "system", boom)
    out = run([pr(7, "alpha")], Runner(before=80, after=75), tmp_path)
    rec = out["records"][0]
    assert rec["dropped"] is True and rec["delta"] == -5
    lines = lb.render(out["records"])
    assert any("SCORE DROP" in line for line in lines)
    assert any(rec["revert"]["command"] in line and "lane-revert-pr.sh 7 alpha" in line for line in lines)


def test_a_drop_under_five_points_does_not_flag_or_print_a_revert(tmp_path):
    out = run([pr(7, "alpha")], Runner(before=80, after=76), tmp_path)
    rec = out["records"][0]
    assert rec["dropped"] is False and rec["revert"] is None
    text = "\n".join(lb.render(out["records"]))
    assert "SCORE DROP" not in text and "revert" not in text.lower()


# --- the manual command the reminders point at -------------------------------------------------------------------

def test_manual_score_command_scores_the_named_pr_and_prints_a_drop_without_running_the_revert(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path, [change_record(20, "to-tasks")])
    (repo / "claude-code-shared" / "skills" / "to-tasks").mkdir(parents=True)
    (repo / "claude-code-shared" / "skills" / "to-tasks" / "SKILL.md").write_text("x")
    runner = Runner(before=90, after=80)
    monkeypatch.setattr(lb, "default_runner", lambda repo_root: runner)
    monkeypatch.setattr(lb, "default_find_change_id", lambda repo_root: (lambda sha: None))
    monkeypatch.setattr(lb, "default_merge_parents", lambda repo_root: (lambda sha: 1))
    assert lb.main(["score", "20", "--repo", str(repo)]) == 0
    text = capsys.readouterr().out
    assert "SCORE DROP: to-tasks 90 -> 80 after PR #20" in text and "lane-revert-pr.sh 20 to-tasks" in text
    assert [call[0] for call in runner.calls] == ["to-tasks", "to-tasks"]
    stored = lb.load_records()["20"]
    assert stored["status"] == "scored" and stored["delta"] == -10
    assert ls.session_line(repo) == ""  # scoring it clears the reminder


def test_manual_score_command_rejects_unknown_or_malformed_prs(tmp_path, capsys):
    repo = make_repo(tmp_path, [change_record(20, "to-seed")])
    assert lb.main(["score", "99", "--repo", str(repo)]) == 1
    assert lb.main(["score", "20; ls", "--repo", str(repo)]) == 2
    assert capsys.readouterr().out == ""


def test_manual_score_command_retries_a_pr_whose_error_record_hit_the_attempt_cap(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path, [change_record(20, "to-seed")])
    (repo / "claude-code-shared" / "skills" / "to-seed").mkdir(parents=True)
    (repo / "claude-code-shared" / "skills" / "to-seed" / "SKILL.md").write_text("x")
    state = Path(ls.config.state_dir())
    state.mkdir(parents=True, exist_ok=True)
    (state / ls.config.BENCHMARK_FILE).write_text(json.dumps({"prs": {"20": {
        "pr": 20, "status": "error", "target": "to-seed", "attempts": lb.MAX_ATTEMPTS, "error": "down"}}}))
    runner = Runner(before=70, after=72)
    monkeypatch.setattr(lb, "default_runner", lambda repo_root: runner)
    assert lb.main(["score", "20", "--repo", str(repo)]) == 0
    assert "nothing to score" not in capsys.readouterr().out
    assert len(runner.calls) == 2
    assert lb.load_records()["20"]["status"] == "scored"


def test_manual_retry_that_fails_again_can_be_retried_again(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, [change_record(20, "to-seed")])
    (repo / "claude-code-shared" / "skills" / "to-seed").mkdir(parents=True)
    (repo / "claude-code-shared" / "skills" / "to-seed" / "SKILL.md").write_text("x")
    runner = Runner(raises=RuntimeError("down"))
    monkeypatch.setattr(lb, "default_runner", lambda repo_root: runner)
    for _ in range(lb.MAX_ATTEMPTS + 2):
        assert lb.main(["score", "20", "--repo", str(repo)]) == 1
    assert len(runner.calls) == lb.MAX_ATTEMPTS + 2


def test_session_line_skips_non_learnings_records_before_json_loads(tmp_path, monkeypatch):
    manual = {"change_id": "chg-00000000ffff", "lane": "manual", "kind": "skill", "touched_units": ["skill:tdd"]}
    repo = make_repo(tmp_path, [change_record(20, "to-tasks"), manual])
    expected = ls.session_line(repo)
    parsed = []
    real_loads = ls.json.loads
    monkeypatch.setattr(ls.json, "loads", lambda text, *args, **kwargs: parsed.append(text) or real_loads(text, *args, **kwargs))
    assert ls.session_line(repo) == expected and "#20 to-tasks" in expected
    parsed = [text for text in parsed if '"change_id"' in text]  # the scorable rule also parses eval.json through json.loads
    assert len(parsed) == 1 and '"learnings"' in parsed[0] and "manual" not in parsed[0]
    assert len(ls.load_change_records(repo)) == 2


# --- benchmark drops for apply commits ---------------------------------------------------------------------------

def write_commits(commits):
    state = Path(ls.config.state_dir())
    state.mkdir(parents=True, exist_ok=True)
    (state / ls.config.BENCHMARK_FILE).write_text(json.dumps({"prs": {}, "commits": commits}))


def _counts_line(repo, learnings):
    """The post-merge metrics line over an empty learnings log: counts only, never the drop text."""
    (learnings / "unified-learnings.jsonl").write_text("")
    return ls.metrics_line(repo, learnings_dir=learnings)


def commit_rec(sha, skill, before, after, dropped):
    return {"commit": sha, "target": skill, "status": "scored", "before": before, "after": after,
            "delta": after - before, "dropped": dropped}


def test_session_line_has_skill_score_drop_and_revert_command_for_a_flagged_commit(tmp_path):
    repo = make_repo(tmp_path, [])
    sha = "ab" * 20
    write_commits({sha: commit_rec(sha, "to-seed", 80, 70, True)})
    line = ls.session_line(repo)
    assert "to-seed" in line and "80 -> 70" in line and "-10" in line
    assert f"git revert --no-edit {sha}" in line


def test_flagged_commit_with_a_change_record_uses_change_revert(tmp_path):
    rec = change_record(20, "to-seed")
    repo = make_repo(tmp_path, [rec])
    write_commits({rec["merged_sha"]: commit_rec(rec["merged_sha"], "to-seed", 80, 70, True)})
    assert f"change-revert.sh {rec['change_id']}" in ls.session_line(repo)
    assert "SCORE DROP" not in _counts_line(repo, tmp_path)


def test_no_flagged_commits_gives_no_drop_text(tmp_path):
    repo = make_repo(tmp_path, [])
    sha = "cd" * 20
    write_commits({sha: commit_rec(sha, "to-seed", 80, 79, False)})
    assert ls.session_line(repo) == ""
    assert "SCORE DROP" not in _counts_line(repo, tmp_path)


def test_nothing_in_the_path_executes_the_revert(tmp_path, monkeypatch):
    repo = make_repo(tmp_path, [])
    sha = "ef" * 20
    write_commits({sha: commit_rec(sha, "to-seed", 80, 70, True)})

    def boom(*args, **kwargs):
        raise AssertionError("process spawned")
    for name in ("run", "Popen", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, boom)
    monkeypatch.setattr(os, "system", boom)
    assert "git revert" in ls.session_line(repo)
    assert "SCORE DROP" not in _counts_line(repo, tmp_path)


# --- eligible-no-eval and pending compaction lines ---------------------------------------------------------------

def _state():
    state = Path(ls.config.state_dir())
    state.mkdir(parents=True, exist_ok=True)
    return state


def test_session_line_lists_an_eligible_skill_with_no_eval_but_not_one_with_an_eval(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    skill_dir = shared.joinpath(*ls.config.EVAL_RUNS_SUBPATH, "has-eval")
    skill_dir.mkdir(parents=True)
    (skill_dir / "eval.json").write_text(json.dumps({"scenarios": []}))
    (_state() / ls.config.EVAL_ELIGIBILITY_FILE).write_text(json.dumps({"eligible": ["has-eval", "no-eval"]}))
    real = ls.config.load_benchmark_doc
    monkeypatch.setattr(ls.config, "load_benchmark_doc", lambda skill, root=None: real(skill, shared))
    learnings = tmp_path / "learnings.jsonl"
    learnings.write_text("")
    monkeypatch.setattr(ls.config, "UNIFIED", learnings)
    line = ls.session_line(make_repo(tmp_path, []))
    assert "eligible, no eval yet" in line and "no-eval" in line and "has-eval" not in line
    assert "no-eval: apply about 32 learnings first (0 with a fix commit so far)" in line
    assert "/improve-skill-benchmarks <skill>" in line


def test_eligible_line_shows_each_skills_saved_next_step(tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    onboard = shared.joinpath(*ls.config.EVAL_RUNS_SUBPATH, "fx", "onboard")
    onboard.mkdir(parents=True)
    (onboard / "preflight.json").write_text(json.dumps(
        {"verdict": "not_ready", "next_steps": ["expected admitted cases 0 < 7: apply about 32 more of its learnings"]}))
    (_state() / ls.config.EVAL_ELIGIBILITY_FILE).write_text(json.dumps({"eligible": ["fx"]}))
    line = ls.eligible_no_eval_line(_state(), shared)
    assert "fx: apply about 32 learnings first" in line


def test_a_pending_compaction_proposal_shows_until_answered_y_or_n(tmp_path):
    sc = _load("suite_compaction")
    path = _state() / ls.config.COMPACTION_PROPOSALS_FILE
    repo = make_repo(tmp_path, [])
    for answer in ("y", "n"):
        sc.add_proposal(path, {"id": f"p-{answer}", "skill": "to-seed", "originals": ["a", "b"], "merged": {}})
        line = ls.session_line(repo)
        assert f"p-{answer}" in line and "y or n" in line
        assert sc.resolve(path, f"p-{answer}", answer)["id"] == f"p-{answer}"
        assert ls.session_line(repo) == ""
    assert sc.resolve(path, "gone", "y") is None
