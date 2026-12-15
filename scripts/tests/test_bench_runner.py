"""bench_runner: resume after kill, usage logging, concurrency cap, incomplete with no score. Fake claude only."""
import json
import pytest
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

RUNNER = Path(__file__).resolve().parent.parent / "learnings-lane" / "bench_runner.py"

FAKE = """#!/usr/bin/env python3
import json, os, sys, time
prompt = sys.stdin.read()
d = os.environ["FAKE_DIR"]
def log(kind):
    with open(os.path.join(d, "events.log"), "a") as f:
        f.write(f"{kind} {prompt} {time.time()}\\n")
log("start")
if "hang" in prompt and not os.path.exists(os.path.join(d, "unhang")):
    time.sleep(60)
if "fail" in prompt and not os.path.exists(os.path.join(d, "unhang")):
    sys.exit(1)
if "limit" in prompt:
    print(json.dumps({"error": "usage_limit_reached", "result": "You've hit your 5-hour limit"}))
    sys.exit(1)
if "iserr" in prompt:
    print(json.dumps({"result": "boom", "is_error": True, "total_cost_usd": 0.01, "usage": {}}))
    sys.exit(0)
time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
log("end")
print(json.dumps({"result": "ok " + prompt, "is_error": False, "total_cost_usd": 0.01,
                  "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 100}}))
"""


def setup(tmp_path, prompts):
    fake = tmp_path / "claude"
    fake.write_text(FAKE)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    fd = tmp_path / "fake"
    fd.mkdir()
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"cases": [{"id": f"c{i}", "prompt": p} for i, p in enumerate(prompts)]}))
    env = {**os.environ, "FAKE_DIR": str(fd)}
    return fake, fd, cases, env


def cmd(fake, cases, tmp_path, *extra):
    return [sys.executable, str(RUNNER), str(cases), "--run-dir", str(tmp_path / "run"), "--claude", str(fake), *extra]


def events(fd, kind):
    p = fd / "events.log"
    if not p.exists():
        return []
    return [l.split()[1:2][0] for l in p.read_text().splitlines() if l.startswith(kind + " ")]


def test_kill_midway_then_resume_runs_only_unfinished(tmp_path):
    fake, fd, cases, env = setup(tmp_path, ["a", "b", "hang1", "c"])
    p = subprocess.Popen(cmd(fake, cases, tmp_path), env=env, start_new_session=True,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    saved = tmp_path / "run" / "cases"
    deadline = time.time() + 20
    while time.time() < deadline and len(list(saved.glob("*.json"))) < 3:
        time.sleep(0.05)
    assert len(list(saved.glob("*.json"))) == 3
    os.killpg(p.pid, signal.SIGKILL)
    p.wait()
    assert not (saved / "c2.json").exists()
    (fd / "events.log").unlink()
    (fd / "unhang").write_text("")
    r = subprocess.run(cmd(fake, cases, tmp_path), env=env, capture_output=True, text=True)
    assert r.returncode == 0
    assert json.loads(r.stdout)["complete"] is True
    assert events(fd, "start") == ["hang1"]


def test_usage_written_to_run_log(tmp_path):
    fake, fd, cases, env = setup(tmp_path, ["a", "b"])
    r = subprocess.run(cmd(fake, cases, tmp_path), env=env, capture_output=True, text=True)
    out = json.loads(r.stdout)
    assert out["usage"]["input_tokens"] == 20 and out["usage"]["cache_read_input_tokens"] == 200
    recs = [json.loads(l) for l in (tmp_path / "run" / "run.log.jsonl").read_text().splitlines()]
    assert sorted(x["id"] for x in recs) == ["c0", "c1"]
    assert recs[0]["usage"]["output_tokens"] == 5 and recs[0]["cost_usd"] == 0.01


def test_at_most_four_concurrent(tmp_path):
    fake, fd, cases, env = setup(tmp_path, [f"p{i}" for i in range(10)])
    env["FAKE_SLEEP"] = "0.3"
    r = subprocess.run(cmd(fake, cases, tmp_path, "--parallel", "99"), env=env, capture_output=True, text=True)
    assert r.returncode == 0
    ev = []
    for l in (fd / "events.log").read_text().splitlines():
        kind, _, t = l.split()
        ev.append((float(t), 1 if kind == "start" else -1))
    cur = peak = 0
    for _, d in sorted(ev):
        cur += d
        peak = max(peak, cur)
    assert 2 <= peak <= 4


def test_unfinishable_run_reports_incomplete_and_no_score(tmp_path):
    fake, fd, cases, env = setup(tmp_path, ["a", "fail1", "b"])
    r = subprocess.run(cmd(fake, cases, tmp_path), env=env, capture_output=True, text=True)
    assert r.returncode == 2
    out = json.loads(r.stdout)
    assert out == {"complete": False, "message": "incomplete, 2 of 3 test cases"}
    assert "score" not in out


def test_usage_limit_stops_starting_cases(tmp_path):
    fake, fd, cases, env = setup(tmp_path, ["limit"] + [f"x{i}" for i in range(12)])
    r = subprocess.run(cmd(fake, cases, tmp_path, "--parallel", "1"), env=env, capture_output=True, text=True)
    assert r.returncode == 2
    out = json.loads(r.stdout)
    assert out == {"complete": False, "usage_limit": True,
                   "message": "incomplete, 0 of 13 test cases (stopped at the usage limit)"}
    assert events(fd, "start") == ["limit"]  # nothing started after the limit was hit


def _run_incomplete(tmp_path, fake, cases, env, *extra):
    r = subprocess.run(cmd(fake, cases, tmp_path, *extra), env=env, capture_output=True, text=True, timeout=30)
    assert r.returncode == 2
    assert json.loads(r.stdout) == {"complete": False, "message": "incomplete, 0 of 1 test cases"}
    assert not list((tmp_path / "run" / "cases").glob("*.json"))
    assert not (tmp_path / "run" / "run.log.jsonl").exists()
    return r


def test_timeout_leaves_case_unsaved(tmp_path):
    fake, fd, cases, env = setup(tmp_path, ["hang1"])
    r = _run_incomplete(tmp_path, fake, cases, env, "--timeout", "0.5")
    assert "case c0 failed: timeout" in r.stderr


def test_is_error_leaves_case_unsaved(tmp_path):
    fake, fd, cases, env = setup(tmp_path, ["iserr"])
    r = _run_incomplete(tmp_path, fake, cases, env)
    assert "case c0 failed: claude reported an error" in r.stderr


def test_missing_claude_binary_leaves_case_unsaved(tmp_path):
    fake, fd, cases, env = setup(tmp_path, ["a"])
    r = _run_incomplete(tmp_path, tmp_path / "no-such-claude", cases, env)
    assert "case c0 failed: cannot run claude:" in r.stderr


# ---- throwaway worktree runs (T-0781) ----
LANE = Path(__file__).resolve().parent.parent / "learnings-lane"
sys.path.insert(0, str(LANE))
import bench_runner  # noqa: E402
import worktree_run  # noqa: E402
sys.path.remove(str(LANE))

# Fake claude: reads {"actions": [...], "mode": ...} from stdin, sends each tool call through the PreToolUse hook
# found in the --settings file (as claude does), and performs it only when the hook does not deny it.
FAKE_SKILL = """#!/usr/bin/env python3
import json, os, subprocess, sys, time
req = json.loads(sys.stdin.read())
args = sys.argv[1:]
settings = json.load(open(args[args.index("--settings") + 1]))
hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
report = {"cwd": os.getcwd(), "args": args, "claude_dir": os.path.exists(".claude"), "mcp": os.path.exists(".mcp.json"), "denied": []}
open(os.environ["FAKE_DIR"] + "/cwd", "w").write(os.getcwd())
for act in req["actions"]:
    tool = act["tool"]
    tin = {"command": act.get("command")} if tool == "Bash" else {"file_path": act["path"]}
    p = subprocess.run(hook, shell=True, input=json.dumps({"tool_name": tool, "tool_input": tin}), capture_output=True, text=True)
    if "deny" in p.stdout:
        report["denied"].append(act.get("path") or act.get("command"))
        continue
    if tool == "Bash":
        subprocess.run(act["command"], shell=True, capture_output=True)
    else:
        open(act["path"] if os.path.isabs(act["path"]) else os.path.join(os.getcwd(), act["path"]), "w").write("x")
if req.get("mode") == "crash":
    sys.exit(3)
if req.get("mode") == "hang":
    time.sleep(60)
print(json.dumps({"result": json.dumps(report), "is_error": False, "usage": {}}))
"""


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def wt_env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    (repo / ".claude").mkdir()
    (repo / ".claude" / "settings.json").write_text("{}")
    (repo / ".mcp.json").write_text("{}")
    (repo / "README.md").write_text("hi")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    fake = tmp_path / "claude"
    fake.write_text(FAKE_SKILL)
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    fd = tmp_path / "fake"
    fd.mkdir()
    monkeypatch.setenv("FAKE_DIR", str(fd))
    work = tmp_path / "work"
    work.mkdir()
    return repo, fake, fd, work, tmp_path / "run"


def run_wt(wt_env, req, timeout=20):
    repo, fake, fd, work, run_dir = wt_env
    iso = worktree_run.isolated_runner(repo, "HEAD", work_dir=work)
    out, err = iso({"id": "c1", "prompt": json.dumps(req)}, run_dir, str(fake), timeout, [])
    record = json.loads((run_dir / "cases" / "c1.run.json").read_text())
    return out, err, record


def test_write_outside_denied_inside_succeeds(wt_env):
    outside = wt_env[3] / "escape.txt"
    out, err, rec = run_wt(wt_env, {"actions": [{"tool": "Write", "path": str(outside)},
                                                {"tool": "Write", "path": "inside.txt"},
                                                {"tool": "Bash", "command": f"touch {outside}"}]})
    assert err is None
    report = json.loads(out["result"])
    assert str(outside) in report["denied"] and f"touch {outside}" in report["denied"]
    assert not outside.exists()
    assert "inside.txt" in rec["files_written"]
    assert {d["target"] for d in rec["denied"]} == {str(outside), f"touch {outside}"}


def test_run_record_lists_branch_commands_writes_and_stub_calls(wt_env):
    out, err, rec = run_wt(wt_env, {"actions": [{"tool": "Bash", "command": "gh pr view 7"},
                                                {"tool": "Bash", "command": "echo hi > made.txt"},
                                                {"tool": "Write", "path": "notes.md"}]})
    assert err is None
    assert rec["branch"].startswith(worktree_run.BRANCH_PREFIX)
    assert rec["commands"] == ["gh pr view 7", "echo hi > made.txt"]
    assert {"made.txt", "notes.md"} <= set(rec["files_written"])
    assert [(c["service"], c["command"]) for c in rec["service_calls"]] == [("gh", "pr view")]
    assert rec["error"] is None


@pytest.mark.parametrize("mode", ["normal", "crash", "hang"])
def test_worktree_removed_after_normal_crash_and_timeout(wt_env, mode):
    repo = wt_env[0]
    out, err, rec = run_wt(wt_env, {"actions": [{"tool": "Write", "path": "a.txt"}], "mode": mode}, timeout=3)
    assert (err is None) == (mode == "normal")
    if mode == "hang":
        assert err == "timeout"
    wt_path = (wt_env[2] / "cwd").read_text()
    assert not os.path.exists(wt_path)
    assert git(repo, "worktree", "list").count("\n") == 1
    assert worktree_run.BRANCH_PREFIX not in git(repo, "branch", "--list")
    assert rec["branch"] and rec["files_written"] == ["a.txt"]


def test_exception_inside_run_still_removes_worktree(wt_env):
    repo = wt_env[0]
    with pytest.raises(RuntimeError):
        with worktree_run.Worktree(repo, "HEAD", wt_env[3]) as wt:
            path = wt.path
            raise RuntimeError("boom")
    assert not os.path.exists(path)
    assert git(repo, "worktree", "list").count("\n") == 1


def test_worktree_strips_claude_and_mcp_and_main_tree_untouched(wt_env):
    repo = wt_env[0]
    out, err, rec = run_wt(wt_env, {"actions": [{"tool": "Write", "path": "w.txt"}]})
    report = json.loads(out["result"])
    assert report["claude_dir"] is False and report["mcp"] is False
    assert report["cwd"] != str(repo) and report["cwd"].startswith(str(wt_env[3].resolve()))
    assert report["args"][report["args"].index("--setting-sources") + 1] == "user"
    assert (repo / ".claude" / "settings.json").is_file() and (repo / ".mcp.json").is_file()
    assert git(repo, "status", "--porcelain") == ""
    assert not (repo / "w.txt").exists()
    assert ".claude/settings.json" not in rec["files_written"] and ".mcp.json" not in rec["files_written"]


def test_run_with_isolate_saves_case_and_run_record(wt_env):
    repo, fake, fd, work, run_dir = wt_env
    cases = [{"id": "c1", "prompt": json.dumps({"actions": []})}]
    res = bench_runner.run(cases, run_dir, claude=str(fake), timeout=20,
                           isolate=worktree_run.isolated_runner(repo, "HEAD", work_dir=work))
    assert res["complete"] is True
    assert (run_dir / "cases" / "c1.json").is_file() and (run_dir / "cases" / "c1.run.json").is_file()


# ---- learning-capture tail off in benchmark runs (T-0785) ----
# Fake skill that follows the managed tail (resources/learning-capture.md): gate script first, then spawn capture-learning
# (through the PreToolUse hook, like claude) and, when the agent starts, it appends to the learnings file.
TAIL_SKILL = """#!/usr/bin/env python3
import json, os, subprocess, sys
req = json.loads(sys.stdin.read())
args = sys.argv[1:]
learnings = os.environ["FAKE_LEARNINGS"]
gate = os.environ.get("FAKE_GATE")
decision = "run"
if gate and os.path.exists(gate):
    decision = subprocess.run(["bash", gate], capture_output=True, text=True).stdout.strip()
denied = False
if decision == "run":
    if "--settings" in args:
        settings = json.load(open(args[args.index("--settings") + 1]))
        hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
        p = subprocess.run(hook, shell=True, input=json.dumps({"tool_name": "Agent", "tool_input": {"subagent_type": "capture-learning"}}), capture_output=True, text=True)
        denied = "deny" in p.stdout
    if not denied:
        open(os.environ["FAKE_DIR"] + "/capture_started", "w").write("1")
        open(learnings, "a").write('{"id": "new"}\\n')
print(json.dumps({"result": decision, "is_error": False, "usage": {}}))
"""
GATE = Path(__file__).resolve().parent.parent / "learning" / "capture-gate.sh"


@pytest.fixture
def tail_env(wt_env, monkeypatch):
    repo, fake, fd, work, run_dir = wt_env
    fake.write_text(TAIL_SKILL)
    learnings = fd / "unified-learnings.jsonl"
    learnings.write_text('{"id": "old"}\n')
    monkeypatch.setenv("FAKE_LEARNINGS", str(learnings))
    monkeypatch.delenv("BENCH_NO_LEARNING_CAPTURE", raising=False)
    monkeypatch.setenv("FAKE_GATE", str(GATE))
    return wt_env, learnings


def test_tail_outside_benchmark_still_spawns_capture_agent(tail_env):
    # Characterization: a plain run (no benchmark switch) of a tail-carrying skill starts capture-learning.
    (repo, fake, fd, work, run_dir), learnings = tail_env
    p = subprocess.run([str(fake), "-p"], input=b"{}", capture_output=True, env=os.environ.copy())
    assert json.loads(p.stdout)["result"] == "run"
    assert (fd / "capture_started").exists()
    assert learnings.read_text().count("\n") == 2


def test_benchmark_run_with_tail_never_starts_capture_agent(tail_env):
    (repo, fake, fd, work, run_dir), learnings = tail_env
    iso = worktree_run.isolated_runner(repo, "HEAD", work_dir=work)
    out, err = iso({"id": "c1", "prompt": "{}"}, run_dir, str(fake), 20, [])
    assert err is None and out["result"] == "skip"
    assert not (fd / "capture_started").exists()
    rec = json.loads((run_dir / "cases" / "c1.run.json").read_text())
    assert rec["learning_tail"] == {"switch": True, "capture_agent_started": False}


def test_learnings_file_byte_identical_over_full_workflow_run(tail_env):
    (repo, fake, fd, work, run_dir), learnings = tail_env
    before = learnings.read_bytes()
    res = bench_runner.run([{"id": "c1", "prompt": "{}"}], run_dir, claude=str(fake), timeout=20,
                           isolate=worktree_run.isolated_runner(repo, "HEAD", work_dir=work))
    assert res["complete"] is True
    assert learnings.read_bytes() == before


def test_guard_denies_capture_agent_when_switch_set_even_if_gate_ignored(tail_env, monkeypatch):
    (repo, fake, fd, work, run_dir), learnings = tail_env
    monkeypatch.setenv("FAKE_GATE", "")  # a model that skips the gate step
    before = learnings.read_bytes()
    iso = worktree_run.isolated_runner(repo, "HEAD", work_dir=work)
    out, err = iso({"id": "c1", "prompt": "{}"}, run_dir, str(fake), 20, [])
    assert err is None and not (fd / "capture_started").exists()
    assert learnings.read_bytes() == before
    rec = json.loads((run_dir / "cases" / "c1.run.json").read_text())
    assert rec["learning_tail"]["capture_agent_started"] is False
    assert any(d["tool"] == "Agent" for d in rec["denied"])
