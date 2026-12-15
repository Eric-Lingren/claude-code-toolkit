"""config.git_run / config.oneline: the git helpers learnings_push uses."""
import importlib.util
import subprocess
from pathlib import Path

LANE = Path(__file__).resolve().parents[1] / "learnings-lane"


def _load(name, alias, where=LANE, ext=".py"):
    spec = importlib.util.spec_from_file_location(alias, where / f"{name}{ext}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


config = _load("config", "config_git_helpers")
lp = _load("learnings-push", "lp_git_helpers", LANE.parent / "learning")


def cp(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


def test_oneline_prefers_stderr_squeezes_whitespace_and_falls_back_to_exit():
    assert config.oneline(cp(1, "out text", "bad\n  thing\n")) == "bad thing"
    assert config.oneline(cp(1, "only  out", "")) == "only out"
    assert config.oneline(cp(7)) == "exit 7"


def test_learnings_push_keeps_its_oneline_alias():
    assert lp._oneline(cp(1, "o", "a\n b")) == "a b" and lp._oneline(cp(3)) == "exit 3"


def test_git_run_sets_no_prompt_env_and_passes_args(monkeypatch):
    seen = {}

    def runner(cmd, **kw):
        seen.update(cmd=cmd, **kw)
        return cp(0, "ok")

    res = config.git_run("/some/repo", "status", "-z", timeout=5, runner=runner)
    assert res.stdout == "ok"
    assert seen["cmd"] == ["git", "status", "-z"] and seen["cwd"] == "/some/repo"
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0" and seen["text"] is True and seen["timeout"] == 5


def test_git_run_timeout_wording(monkeypatch):
    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 3)

    plain = config.git_run(".", "fetch", timeout=3, runner=boom)
    assert (plain.returncode, plain.stdout, plain.stderr) == (124, "", "git fetch timed out")
    named = config.git_run(".", "fetch", timeout=3, runner=boom, timeout_secs_in_message=True)
    assert named.stderr == "git fetch timed out after 3s"


def test_default_runner_uses_subprocess_run_at_call_time(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return cp(0, "x")

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert lp._git("/r", "log").stdout == "x"
    cmd, kw = calls[0]
    assert cmd == ["git", "log"] and kw["capture_output"] is True and kw["check"] is False and kw["cwd"] == "/r"


def test_learnings_push_git_timeout_wording_has_no_seconds(monkeypatch):
    def fake_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", fake_run)
    assert lp._git("/r", "push", timeout=9).stderr == "git push timed out"
