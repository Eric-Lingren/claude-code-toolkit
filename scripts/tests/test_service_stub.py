"""Service stub, end to end: a fake skill run calls shimmed gh and circleci."""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "learnings-lane"))
import service_stub as ss  # noqa: E402

# Leaves a sentinel if anything in a run opens a network socket.
SITECUSTOMIZE = '''
import socket, os
def _boom(self, *a, **k):
    open(os.environ["SOCKET_SENTINEL"], "a").write("socket\\n")
    raise OSError("blocked")
socket.socket.connect = _boom
socket.socket.connect_ex = _boom
'''


def fake_skill(run, cmds, tmp_path):
    hook = tmp_path / "hook"
    hook.mkdir(exist_ok=True)
    (hook / "sitecustomize.py").write_text(SITECUSTOMIZE)
    env = run.env()
    env["PYTHONPATH"] = str(hook)
    env["SOCKET_SENTINEL"] = str(tmp_path / "sentinel")
    out = [subprocess.run(c, env=env, capture_output=True, text=True, check=True).stdout for c in cmds]
    return out, tmp_path / "sentinel"


def make_run(tmp_path):
    fx = tmp_path / "fx"
    fx.mkdir()
    (fx / "gh.json").write_text(json.dumps({"commands": {"pr view": {"number": 7, "state": "OPEN"}}}))
    (fx / "circleci.json").write_text(json.dumps({"default": {"workflows": []}}))
    return ss.StubRun(tmp_path / "run", fx)


def test_gh_call_recorded_with_sample_response_and_no_socket(tmp_path):
    run = make_run(tmp_path)
    (out,), sentinel = fake_skill(run, [["gh", "pr", "view", "7", "--json", "state"]], tmp_path)
    assert json.loads(out) == {"number": 7, "state": "OPEN"}
    rec = ss.calls(run.record_path)
    assert len(rec) == 1
    assert rec[0]["service"] == "gh" and rec[0]["command"] == "pr view"
    assert rec[0]["arguments"] == ["pr", "view", "7", "--json", "state"]
    assert not sentinel.exists()


def test_expected_calls_helper_pass_and_fail(tmp_path):
    run = make_run(tmp_path)
    fake_skill(run, [["gh", "pr", "view", "7"], ["circleci", "pipeline", "list"]], tmp_path)
    ok = ss.expected_calls_fired(run.record_path, [
        {"service": "gh", "command": "pr view"}, {"service": "circleci"}])
    assert ok["verdict"] == "pass"
    bad = ss.expected_calls_fired(run.record_path, [
        {"service": "gh", "command": "pr view"}, {"service": "gh", "command": "pr merge"}])
    assert bad["verdict"] == "fail"
    assert bad["missing"] == [{"service": "gh", "command": "pr merge"}]


def test_unknown_service_call_recorded_with_generic_response(tmp_path):
    run = make_run(tmp_path)
    run.add_service("linear")  # no fixture file for it
    (out,), sentinel = fake_skill(run, [["linear", "issue", "get", "X-1"]], tmp_path)
    assert json.loads(out) == ss.GENERIC_RESPONSE
    assert ss.calls(run.record_path)[0]["service"] == "linear"
    (out2,), _ = fake_skill(run, [["gh", "issue", "list"]], tmp_path)
    assert json.loads(out2) == ss.GENERIC_RESPONSE
    assert not sentinel.exists()
