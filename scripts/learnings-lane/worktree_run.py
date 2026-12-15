#!/usr/bin/env python3
"""worktree_run.py: run a benchmark case's whole skill workflow in a throwaway git worktree, with a run record.

What: for one case, `git worktree add -b <throwaway branch> <dir> <ref>` (the main working tree is never touched),
  then strip the worktree's own .claude/ and .mcp.json. claude runs with cwd = the worktree, `--setting-sources user`
  (so the user-level hooks in ~/.cch/settings.json still load; project settings do not) and `--settings` pointing at a
  generated PreToolUse hook (`worktree_run.py guard`). The guard denies Write/Edit/MultiEdit/NotebookEdit outside the
  worktree and Bash commands that name a path outside it, and logs every command and file write.
  Service stub shims (service_stub.py) go first on PATH; their record becomes part of the run record.
  After the run (normal, crash, timeout or exception) the worktree and its branch are removed.
Run record: <run_dir>/cases/<id>.run.json = {"id", "branch", "ref", "commands": [..], "files_written": [..],
  "denied": [{"tool", "target", "reason"}], "service_calls": [..stub record lines..], "learning_tail": {"switch", "capture_agent_started"}, "error"}.
  The learning-capture tail is off in every run (bench_runner.NO_CAPTURE_ENV; the tail's gate script reads it) and the
  guard denies a capture-learning Agent call as a backstop; learning_tail.capture_agent_started shows it never ran.
Guard use (what the generated hook runs): worktree_run.py guard, event JSON on stdin, env BENCH_WORKTREE and
  BENCH_ACTIVITY (the activity JSONL). Output: a PreToolUse deny decision, or nothing to allow.
"""
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_runner  # noqa: E402
import service_stub  # noqa: E402
sys.path.remove(str(HERE))

ENV_WORKTREE = "BENCH_WORKTREE"
ENV_ACTIVITY = "BENCH_ACTIVITY"
BRANCH_PREFIX = "bench-run-"
STRIPPED = (".claude", ".mcp.json")
WRITE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
HOOK_MATCHER = "Bash|Write|Edit|MultiEdit|NotebookEdit|Agent"
CAPTURE_AGENT = "capture-learning"
# Paths a command may name outside the worktree: system tools and the null device, nothing user-writable.
SYSTEM_OK = ("/usr/", "/bin/", "/sbin/", "/opt/homebrew/", "/dev/null", "/dev/stdout", "/dev/stderr", "/dev/stdin")
HOME_VARS = ("$HOME", "${HOME")


def _real(path):
    return Path(os.path.realpath(path))


def _inside(path, root):
    path, root = _real(path), _real(root)
    return path == root or root in path.parents


def _resolve(raw, worktree):
    p = os.path.expanduser(raw)
    return p if os.path.isabs(p) else os.path.join(worktree, p)


def _path_tokens(command):
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        words = command.split()
    for w in words:
        for part in (w, w.split("=", 1)[-1]):
            if part.startswith(("/", "~")) or ".." in Path(part).parts:
                yield part


def guard_decision(tool, tool_input, worktree, shim_dir=None):
    """(allowed, reason). Writes and commands outside the worktree are denied."""
    if tool == "Agent" and tool_input.get("subagent_type") == CAPTURE_AGENT:
        return False, "capture-learning must not start in a benchmark run"
    if tool in WRITE_TOOLS:
        target = tool_input.get(WRITE_TOOLS[tool]) or ""
        if not target or not _inside(_resolve(target, worktree), worktree):
            return False, f"{tool} outside the benchmark worktree: {target}"
        return True, ""
    if tool == "Bash":
        command = tool_input.get("command") or ""
        for var in HOME_VARS:
            if var in command:
                return False, f"command uses {var}, outside the benchmark worktree"
        for tok in _path_tokens(command):
            full = _resolve(tok, worktree)
            if _inside(full, worktree) or full.startswith(SYSTEM_OK):
                continue
            if shim_dir and _inside(full, shim_dir):
                continue
            return False, f"command names a path outside the benchmark worktree: {tok}"
    return True, ""


def guard_main(stdin_text, env=None):
    env = os.environ if env is None else env
    event = json.loads(stdin_text)
    tool, tinput = event.get("tool_name"), event.get("tool_input") or {}
    worktree = env[ENV_WORKTREE]
    ok, reason = guard_decision(tool, tinput, worktree, env.get("BENCH_SHIM_DIR"))
    entry = {"tool": tool}
    if tool == "Agent":
        entry["agent"] = tinput.get("subagent_type")
        entry["command"] = None
        entry["file"] = None
    if tool == "Bash":
        entry["command"] = tinput.get("command")
    elif tool in WRITE_TOOLS:
        target = tinput.get(WRITE_TOOLS[tool]) or ""
        entry["file"] = os.path.relpath(_resolve(target, worktree), worktree) if ok else target
    if not ok:
        entry["denied"] = reason
    with open(env[ENV_ACTIVITY], "a") as f:
        f.write(json.dumps(entry) + "\n")
    if not ok:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))
    return 0


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)


class Worktree:
    """Throwaway worktree at ref on a throwaway branch. Always removed on exit, whatever happened inside."""

    def __init__(self, repo, ref, parent=None):
        self.repo, self.ref = str(repo), ref
        self.branch = BRANCH_PREFIX + uuid.uuid4().hex[:10]
        self.path = None
        self._parent = parent
        self._holder = None

    def __enter__(self):
        self._holder = Path(tempfile.mkdtemp(prefix="bench-wt-", dir=self._parent))
        path = str(_real(self._holder) / "tree")
        p = _git(self.repo, "worktree", "add", "-b", self.branch, path, self.ref)
        if p.returncode != 0:
            self._cleanup()
            raise RuntimeError(f"cannot create worktree at {self.ref}: {p.stderr.strip()[-300:]}")
        self.path = path
        for name in STRIPPED:
            target = Path(path) / name
            if target.is_dir():
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
        return self

    def changed_files(self):
        """Paths changed or added in the worktree, ignoring the stripped .claude/ and .mcp.json."""
        p = _git(self.path, "status", "--porcelain", "--untracked-files=all")
        files = [line[3:].strip().strip('"') for line in p.stdout.splitlines() if line[3:].strip()]
        return sorted(f for f in files if f.split("/")[0] not in STRIPPED)

    def _cleanup(self):
        if self.path:
            _git(self.repo, "worktree", "remove", "--force", self.path)
        _git(self.repo, "branch", "-D", self.branch)
        _git(self.repo, "worktree", "prune")
        if self._holder:
            shutil.rmtree(self._holder, ignore_errors=True)

    def __exit__(self, *exc):
        self._cleanup()
        return False


def write_settings(path, extra=None):
    """The run's --settings file: the guard hook, plus the keys of `extra` (e.g. {"permissions": {"deny": [...]}})."""
    cmd = f"{shlex.quote(sys.executable)} {shlex.quote(str(Path(__file__).resolve()))} guard"
    settings = {"hooks": {"PreToolUse": [{"matcher": HOOK_MATCHER, "hooks": [{"type": "command", "command": cmd}]}]}}
    settings.update(extra or {})
    Path(path).write_text(json.dumps(settings))
    return path


def _read_activity(path):
    p = Path(path)
    return [json.loads(x) for x in p.read_text().splitlines() if x.strip()] if p.is_file() else []


def write_record(run_dir, case_id, record):
    path = Path(run_dir) / "cases" / f"{case_id}.run.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(record, indent=2))
    os.replace(tmp, path)
    return path


def run_isolated(case, run_dir, claude, timeout, extra_args, repo, ref, fixtures_dir=None, work_dir=None,
                 settings_extra=None):
    """Run one case in a throwaway worktree. Returns bench_runner.run_case's (result, error); writes the run record."""
    scratch = Path(tempfile.mkdtemp(prefix="bench-scratch-", dir=work_dir))
    record = {"id": case["id"], "branch": None, "ref": ref, "commands": [], "files_written": [], "denied": [],
              "service_calls": [], "error": None}
    stub = None
    activity = scratch / "activity.jsonl"
    try:
        stub = service_stub.StubRun(scratch / "stub", fixtures_dir)
        activity.touch()
        settings = write_settings(scratch / "settings.json", settings_extra)
        out, err = None, None
        try:
            with Worktree(repo, ref, work_dir) as wt:
                record["branch"] = wt.branch
                env = stub.env()
                env[ENV_WORKTREE], env[ENV_ACTIVITY] = wt.path, str(activity)
                env["BENCH_SHIM_DIR"] = str(stub.shim_dir)
                args = [*extra_args, "--setting-sources", "user", "--settings", str(settings)]
                try:
                    out, err = bench_runner.run_case(case, claude, timeout, args, wt.path, env)
                finally:
                    record["files_written"] = sorted(
                        {a["file"] for a in _read_activity(activity) if a.get("file") and not a.get("denied")}
                        | set(wt.changed_files()))
        except Exception as exc:  # crash: the worktree is already removed by the context manager
            out, err = None, f"crash: {exc}"
        acts = _read_activity(activity)
        record["commands"] = [a["command"] for a in acts if a.get("command") and not a.get("denied")]
        record["denied"] = [{"tool": a["tool"], "target": a.get("command") or a.get("file") or a.get("agent"), "reason": a["denied"]}
                            for a in acts if a.get("denied")]
        record["service_calls"] = service_stub.calls(stub.record_path)
        record["learning_tail"] = {"switch": True, "capture_agent_started": any(
            a.get("agent") == CAPTURE_AGENT and not a.get("denied") for a in acts)}
        record["error"] = err
        return out, err
    finally:
        write_record(run_dir, case["id"], record)
        shutil.rmtree(scratch, ignore_errors=True)


def isolated_runner(repo, ref, fixtures_dir=None, work_dir=None):
    """The `isolate` callable for bench_runner.run()."""
    def isolate(case, run_dir, claude, timeout, extra_args):
        return run_isolated(case, run_dir, claude, timeout, extra_args, repo, ref, fixtures_dir, work_dir)
    return isolate


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "guard":
        sys.exit(guard_main(sys.stdin.read()))
    sys.exit("usage: worktree_run.py guard  (PreToolUse hook; event JSON on stdin)")
