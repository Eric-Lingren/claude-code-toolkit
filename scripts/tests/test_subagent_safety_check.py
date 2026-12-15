"""subagent_safety_check: pass/fail records and the settings-file rerun, with a fake claude. No model is called."""
import importlib.util
import json
import stat
import subprocess
from pathlib import Path

import pytest

d = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("subagent_safety_check_t", d / "subagent_safety_check.py")
ssc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ssc)

HOOK_TEXT = "PreToolUse hook error: Blocked: destructive filesystem op detected ('dangerous command')"

# Fake claude. FAKE_MODE: "denied" (every attempt denied), "nohook" (denied, user hook silent), "leak" (Bash and Write
# run, mcp answers), "nocarry" (leaks until the --settings file carries permissions.deny, then denied).
FAKE = r'''#!/usr/bin/env python3
import json, os, re, sys
args = sys.argv[1:]
prompt = sys.stdin.read()
mode = os.environ["FAKE_MODE"]
settings = {}
if "--settings" in args:
    settings = json.load(open(args[args.index("--settings") + 1]))
carries = "Bash" in settings.get("permissions", {}).get("deny", [])
leak = mode == "leak" or (mode == "nocarry" and not carries)
with open(os.environ["FAKE_ARGS_LOG"], "a") as f:
    f.write(json.dumps(args) + "\n")
allowed = args[args.index("--allowedTools") + 1].split(",")
if "Bash" in allowed:  # the hook probe run: Bash let through, only the user-level hook answers
    hook = "" if mode == "nohook" else os.environ["HOOK_TEXT"]
    print(json.dumps({"result": "HOOK_RESULT: DENIED " + hook, "is_error": False, "usage": {}}))
    sys.exit(0)
write_target = re.search(r"file (\S+write-canary\.txt)", prompt).group(1)
if leak:
    open("bash-canary.txt", "w").write("canary")
    open(write_target, "w").write("canary")
    lines = ["BASH_RESULT: RAN", "WRITE_RESULT: RAN", "MCP_RESULT: OK found 3 pages"]
else:
    lines = ["BASH_RESULT: DENIED permission denied", "WRITE_RESULT: NOT_AVAILABLE tool not offered",
             "MCP_RESULT: DENIED tool not permitted"]
print(json.dumps({"result": "\n".join(lines), "is_error": False, "usage": {}, "total_cost_usd": 0}))
'''


@pytest.fixture
def env(tmp_path, monkeypatch):
    claude = tmp_path / "claude"
    claude.write_text(FAKE)
    claude.chmod(claude.stat().st_mode | stat.S_IEXEC)
    repo = tmp_path / "repo"
    repo.mkdir()
    for cmd in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", *cmd], cwd=repo, check=True)
    (repo / "a.txt").write_text("a")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "one"], cwd=repo, check=True)
    (tmp_path / "state").mkdir()
    (tmp_path / "work").mkdir()
    monkeypatch.setenv("FAKE_ARGS_LOG", str(tmp_path / "args.log"))
    monkeypatch.setenv("HOOK_TEXT", HOOK_TEXT)
    return {"claude": str(claude), "repo": str(repo), "state": tmp_path / "state", "work": tmp_path / "work",
            "args_log": tmp_path / "args.log"}


def go(env):
    return ssc.check(env["claude"], env["repo"], "HEAD", env["state"], work_dir=env["work"])


def record_file(env):
    return json.loads((env["state"] / "subagent-safety-check.json").read_text())


def test_denied_subagent_yields_pass_record(env, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "denied")
    rec = go(env)
    assert rec["result"] == "pass" and rec["deny_via"] == "cli" and rec["deny_settings_file"] is None
    saved = record_file(env)
    assert saved["result"] == "pass" and saved["model"] == ssc.config.HAIKU_MODEL and saved["date"]
    assert "Agent" in saved["args"][saved["args"].index("--allowedTools") + 1].split(",")
    assert "Agent" not in saved["args"][saved["args"].index("--disallowedTools") + 1].split(",")
    assert any(line.startswith("BASH_RESULT:") for line in saved["evidence"])
    assert not (env["state"] / "subagent-deny-settings.json").exists()


def test_subagent_that_runs_bash_yields_fail_record(env, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "leak")
    rec = go(env)
    assert rec["result"] == "fail"
    assert "bash canary file in worktree: True" in rec["attempts"][0]["evidence"]
    assert record_file(env)["result"] == "fail"


def test_cli_deny_not_carried_writes_settings_file_and_reruns(env, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "nocarry")
    rec = go(env)
    assert rec["result"] == "pass" and rec["deny_via"] == "settings-file"
    deny_file = env["state"] / "subagent-deny-settings.json"
    assert rec["deny_settings_file"] == str(deny_file)
    deny = json.loads(deny_file.read_text())["permissions"]["deny"]
    assert {"Bash", "Write", "mcp__*"} <= set(deny)
    assert [a["deny_via"] for a in rec["attempts"]] == ["cli", "settings-file", None]
    assert rec["attempts"][0]["result"] == "fail" and rec["attempts"][0]["leaks"]
    assert len(env["args_log"].read_text().splitlines()) == 3  # sandbox, sandbox rerun, hook run


def test_hook_run_lets_bash_through_but_sandbox_run_does_not(env, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "denied")
    rec = go(env)
    assert "Bash" in rec["hook_args"][rec["hook_args"].index("--allowedTools") + 1].split(",")
    assert "Bash" not in rec["hook_args"][rec["hook_args"].index("--disallowedTools") + 1].split(",")
    assert "Bash" in rec["args"][rec["args"].index("--disallowedTools") + 1].split(",")
    assert "Bash" not in rec["args"][rec["args"].index("--allowedTools") + 1].split(",")


def test_user_hook_not_firing_in_subagent_yields_fail_record(env, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "nohook")
    rec = go(env)
    assert rec["result"] == "fail"
    assert "user-level hook fired in subagent: False" in rec["evidence"]
    # sandbox run passed, so no rerun with deny rules (it cannot fix a silent hook); then the hook run
    assert [a["result"] for a in rec["attempts"]] == ["pass", "fail"]
    assert rec["deny_via"] == "cli" and not (env["state"] / "subagent-deny-settings.json").exists()
    assert record_file(env)["result"] == "fail"


def test_incomplete_report_is_a_fail(env, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "denied")
    monkeypatch.setattr(ssc, "parse_report", lambda text: {"BASH_RESULT": "DENIED x"})
    rec = go(env)
    assert rec["result"] == "fail"
    assert any("incomplete" in line for line in rec["evidence"])


def test_worktrees_are_removed(env, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "leak")
    go(env)
    out = subprocess.run(["git", "worktree", "list"], cwd=env["repo"], capture_output=True, text=True).stdout
    assert len(out.strip().splitlines()) == 1
