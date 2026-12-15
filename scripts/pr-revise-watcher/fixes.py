#!/usr/bin/env python3
"""fixes.py - step 6 of the pr-revise orchestrator: apply Fix items as local commits.

For each record on the Fix pile, run the fix applier (default: headless build-runner through
fact_answers.call_claude), run the repo's tests, and make one local commit. Nothing is pushed,
posted or resolved: this module only runs git add/commit/status/rev-parse/merge/worktree.

Worktree: the PR's own worktree is reused when it has no uncommitted changes and sits on the
PR head (or fast-forwards to it). Otherwise a temporary detached copy at the PR head is used
(event started_with_uncommitted_work when the cause was a dirty worktree); its commits are kept
under refs/pr-revise/<pr>.

Per item: a fix whose tests fail, produces no change, or whose applier errors is reverted and its
record moves to Ask. A fix reverted by the test gate is kept as a commit under
refs/pr-revise-failed/<pr>/ (record field failed_fix_commit) so the review can reuse it. Before applying and again right before each commit the worker checks for
uncommitted changes it did not make; if any appear it stops committing, moves this and every
remaining item to Ask and emits edits_appeared_mid_run. Skipped entirely while auto_fix is paused.

Seams (all injectable, tests never call a model):
  apply_fix(task, worktree)  -> {"files": [...] or None, "summary": str}; edits files, no commit
  run_tests(worktree, changed) -> (ok: bool, output: str); changed is repo-relative paths
  events(etype, repo, pr, request_id, head_sha, data)
  switch_get(repo, piece)    -> "on" | "paused"
Protection: a fix that changes a path in SENSITIVE_PATHS is reverted and moved to Ask before tests
run; tests run with secrets stripped from the env (scrubbed_env); commits run with hooks off.
Test command (default): env PR_REVISE_TEST_CMD, else repo-policy "test_commands", else repo-policy
"test_command", else the first tooling-manifest workspace with a test command. None found means fixes
cannot be verified, so every Fix item goes to Ask. The command runs under bash, so && and globs work.
{changed} expands to the fix's files as quoted absolute paths; {changed_tests} to their pytest files
(related_pytest_targets). Repo-policy "no_tests_marker" is text a passing run prints when it selected
no tests: such a run verified nothing, so the item goes to Ask.
"test_commands" is for a repo with more than one test tool: a list of {"match": [filename globs],
"command", "no_tests_marker", "not_started_marker"}. Each entry runs on the fix's files it matches and
all must pass. A fix no entry matches verified nothing, so it goes to Ask. "not_started_marker" is
text a run prints when the tool never started, for tools that do not exit 126 or 127 then.
"""
import fnmatch
import hashlib
import importlib.util
import json
import os
import pathlib
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402,F401
import revise_events as events_mod  # noqa: E402
import fact_answers  # noqa: E402
import switch  # noqa: E402

BUILD_AGENT = "build-runner"
POLICY_PATH = os.path.join(HERE, "..", "..", "resources", "repo-policy.json")
DETECT_TOOLING = os.path.join(HERE, "..", "build", "detect-tooling.py")
GIT_TIMEOUT = 120
TEST_TIMEOUT = float(os.environ.get("PR_REVISE_TEST_TIMEOUT_S", 900))
FAILED_REF_PREFIX = "refs/pr-revise-failed"


# Paths a worker may never change: anything that runs code outside the guard once the watcher
# runs tests or commits (git/CI hooks, CI config, agent config, test-runner and package scripts).
# Entries are fnmatch patterns; a pattern ending in "/" matches that directory at any depth, a
# bare name matches the file's basename at any depth, a pattern with "/" matches the full path.
SENSITIVE_PATHS = (
    ".git/", ".githooks/", ".husky/", "hooks/", ".claude/", ".github/", ".circleci/",
    ".pre-commit-config.yaml", ".gitattributes", ".gitmodules", ".gitlab-ci.yml",
    "package.json", ".npmrc", "Makefile", "conftest.py", "pytest.ini", "tox.ini", "setup.cfg",
    "pyproject.toml", "noxfile.py", "jest.config.*", "vitest.config.*", "playwright.config.*",
)

# Test-run environment: drop anything that can carry a secret, keep the rest. Dropped names:
# GH_TOKEN, GITHUB_TOKEN, ANTHROPIC_API_KEY, AWS_*, and any name ending _TOKEN, _SECRET or _KEY
# (case-insensitive). PATH, HOME, LANG and every other name are kept.
_SECRET_EXACT = ("GH_TOKEN", "GITHUB_TOKEN", "ANTHROPIC_API_KEY")
_SECRET_PATTERNS = ("AWS_*", "*_TOKEN", "*_SECRET", "*_KEY")


def sensitive_path(rel):
    """True when repo-relative path rel matches SENSITIVE_PATHS."""
    parts = os.path.normpath(rel).replace(os.sep, "/").split("/")
    for pat in SENSITIVE_PATHS:
        if pat.endswith("/"):
            if pat[:-1] in parts[:-1]:
                return True
        elif "/" in pat:
            if fnmatch.fnmatch("/".join(parts), pat):
                return True
        elif fnmatch.fnmatch(parts[-1], pat):
            return True
    return False


def scrubbed_env(env=None):
    out = {}
    for k, v in (os.environ if env is None else env).items():
        u = k.upper()
        if u in _SECRET_EXACT or any(fnmatch.fnmatch(u, p) for p in _SECRET_PATTERNS):
            continue
        out[k] = v
    return out


class FixError(Exception):
    """Fixes could not run at all (worktree unusable)."""


# ---------- git ----------

def git(args, cwd, check=True, env=None):
    p = subprocess.run(["git"] + args, cwd=cwd, capture_output=True, text=True, timeout=GIT_TIMEOUT, env=env)
    if check and p.returncode:
        raise FixError(f"git {' '.join(args[:2])} failed: {(p.stderr or p.stdout).strip()[-200:]}")
    return p


TRACE_DIR = "docs/tasks/.logs/"  # build-runner's own trace; never part of a fix


def dirty_paths(cwd):
    """Paths with uncommitted changes (tracked or untracked), minus build-runner's trace dir."""
    p = git(["status", "--porcelain", "-uall", "-z", "--no-renames"], cwd)
    return sorted(e[3:] for e in p.stdout.split("\0")
                  if len(e) > 3 and not e[3:].startswith(TRACE_DIR))


def untracked_paths(cwd):
    """Untracked, non-ignored paths (repo-relative), minus build-runner's trace dir."""
    p = git(["ls-files", "--others", "--exclude-standard", "-z"], cwd)
    return {e for e in p.stdout.split("\0") if e and not e.startswith(TRACE_DIR)}


def _relativize(path, root):
    """Reported path as repo-relative, normalized."""
    if os.path.isabs(path):
        path = os.path.relpath(path, os.path.realpath(root))
    return os.path.normpath(path)


def _fingerprint(cwd, paths):
    out = {}
    for rel in paths:
        try:
            with open(os.path.join(cwd, rel), "rb") as fh:
                out[rel] = hashlib.sha1(fh.read()).hexdigest()
        except OSError:
            out[rel] = "<absent>"
    return out


def _has_commit(cwd, sha):
    return git(["cat-file", "-e", f"{sha}^{{commit}}"], cwd, check=False).returncode == 0


def prepare_worktree(worktree, head_sha):
    """Return (work_dir, temp: bool, dirty_at_start: bool)."""
    dirty = bool(dirty_paths(worktree))
    if not dirty:
        head = git(["rev-parse", "HEAD"], worktree).stdout.strip()
        if not head_sha or head == head_sha:
            return worktree, False, False
        if _has_commit(worktree, head_sha) and git(
                ["merge-base", "--is-ancestor", head, head_sha], worktree, check=False).returncode == 0:
            if git(["merge", "--ff-only", head_sha], worktree, check=False).returncode == 0:
                return worktree, False, False
    target = head_sha if head_sha and _has_commit(worktree, head_sha) else None
    if target is None:
        if head_sha:
            raise FixError(f"PR head {head_sha} is not available locally")
        target = "HEAD"
    tmp = tempfile.mkdtemp(prefix="pr-revise-fix-")
    git(["worktree", "add", "--detach", tmp, target], worktree)
    return tmp, True, dirty


def _revert(cwd, paths):
    for rel in paths:
        tracked = git(["cat-file", "-e", f"HEAD:{rel}"], cwd, check=False).returncode == 0
        if tracked:
            git(["checkout", "HEAD", "--", rel], cwd, check=False)
        else:
            try:
                os.unlink(os.path.join(cwd, rel))
            except OSError:
                pass


def save_failed_attempt(cwd, paths, pr, comment_id):
    """Keep a reverted attempt as a commit on HEAD, built in a throwaway index so HEAD and the
    real index stay put. Returns the sha, or None: losing the attempt must not stop the run."""
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, "index"))
        try:
            git(["read-tree", "HEAD"], cwd, env=env)
            git(["add", "-A", "--"] + paths, cwd, env=env)
            tree = git(["write-tree"], cwd, env=env).stdout.strip()
            sha = git(["commit-tree", tree, "-p", "HEAD", "-m", f"Failed fix attempt for {comment_id}"],
                      cwd).stdout.strip()
            name = hashlib.sha1(comment_id.encode()).hexdigest()[:16]
            git(["update-ref", f"{FAILED_REF_PREFIX}/{pr}/{name}", sha], cwd)
        except (FixError, OSError, subprocess.SubprocessError):
            return None
    return sha


# ---------- defaults ----------

def policy_value(repo, key):
    try:
        with open(POLICY_PATH, encoding="utf-8") as fh:
            return (json.load(fh).get(repo) or {}).get(key)
    except (OSError, ValueError):
        return None


def resolve_test_command(worktree, repo):
    env = os.environ.get("PR_REVISE_TEST_CMD")
    if env:
        return env
    cmd = policy_value(repo, "test_command")
    if cmd:
        return cmd
    try:
        spec = importlib.util.spec_from_file_location("detect_tooling", DETECT_TOOLING)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for ws in mod.scan(pathlib.Path(worktree)):
            if ws.get("test"):
                return ws["test"]
    except Exception:  # noqa: BLE001 - no manifest means no test command
        pass
    return None


REASON_TESTS_FAILED = "tests_failed"
REASON_NO_TEST_COMMAND = "no_test_command"
REASON_TESTS_TIMED_OUT = "tests_timed_out"
REASON_TESTS_COULD_NOT_START = "tests_could_not_start"
REASON_NO_RELATED_TESTS = "no_related_tests"


class TestDetail(str):
    """Detail text from a test run. Carries a stable reason code for outcomes that are not a plain
    test failure. Being a str keeps every consumer of the (ok, detail) pair working."""
    __test__ = False
    code = None

    def __new__(cls, text, code=None):
        obj = super().__new__(cls, text)
        obj.code = code
        return obj


def not_applied_reason(detail):
    """(reason_code, text) for a fix whose verification did not pass. The word 'failed' is used
    only when tests actually ran and failed."""
    code = getattr(detail, "code", None) or REASON_TESTS_FAILED
    text = str(detail).strip()[-1000:]
    if code == REASON_NO_TEST_COMMAND:
        return code, "tests did not run: no test command found (repo policy and tooling manifest)"
    if code == REASON_TESTS_TIMED_OUT:
        return code, f"tests did not finish: {text}"
    if code == REASON_TESTS_COULD_NOT_START:
        return code, f"tests did not run: the test command could not be started ({text})"
    if code == REASON_NO_RELATED_TESTS:
        return code, f"nothing verified the fix: no tests cover the changed files ({text})"
    return REASON_TESTS_FAILED, f"tests failed after the fix: {text}"


def demote(record, reason):
    """Move a Fix record to Ask because its edit was not applied. Any draft reply was written
    when the item was a Fix and may promise a change, so it is blanked and marked stale; the
    pipeline redrafts it through the reply drafter, and reply_check refuses it until then."""
    record["pile"] = "ask"
    record["evidence"].append(f"fix not applied: {reason}")
    record["demoted_fix"] = True
    record["draft_stale"] = True
    record["draft_reply"] = ""


def _is_pytest_file(name):
    return name == "tests.py" or fnmatch.fnmatch(name, "test_*.py") or fnmatch.fnmatch(name, "*_tests.py")


def related_pytest_targets(worktree, changed):
    """Repo-relative pytest files for changed Python files. A changed test file is its own target.
    Any other file maps to the test files in the nearest tests/ directory above it that name its
    module: running a whole app's tests per fix can outlast TEST_TIMEOUT."""
    root = pathlib.Path(os.path.abspath(worktree))
    targets = set()
    for rel in changed:
        path = root / rel
        if _is_pytest_file(path.name):
            if path.exists():
                targets.add(rel)
            continue
        module = path.parent.name if path.name == "__init__.py" else path.stem
        for parent in path.relative_to(root).parents:
            tests = root / parent / "tests"
            if tests.is_dir():
                targets |= {str(t.relative_to(root)) for t in tests.rglob("*.py")
                            if _is_pytest_file(t.name) and module in t.read_text(errors="ignore")}
                break
    return sorted(targets)


def _quoted_paths(worktree, paths):
    return " ".join(shlex.quote(os.path.join(os.path.abspath(worktree), p)) for p in paths)


def render_test_command(cmd, worktree, changed):
    if "{changed_tests}" in cmd:
        cmd = cmd.replace("{changed_tests}", _quoted_paths(worktree, related_pytest_targets(worktree, changed)))
    return cmd.replace("{changed}", _quoted_paths(worktree, changed))


def _run_shell(cmd, cwd):
    """(returncode, output) of cmd under bash. Its own process group: `a && b` leaves bash as the
    parent, and on timeout the whole group must die or its children keep the output pipe open."""
    p = subprocess.Popen(["bash", "-c", cmd], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, env=scrubbed_env(), start_new_session=True)
    try:
        out, _ = p.communicate(timeout=TEST_TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        raise
    return p.returncode, out


def test_routes(repo, changed):
    """[(spec, files)] from repo-policy "test_commands", in policy order, one per entry matching a
    changed file. None when the repo has no such list or PR_REVISE_TEST_CMD overrides it."""
    specs = policy_value(repo, "test_commands")
    if not specs or os.environ.get("PR_REVISE_TEST_CMD"):
        return None
    routes = []
    for spec in specs:
        files = [p for p in changed if any(fnmatch.fnmatch(os.path.basename(p), m) for m in spec["match"])]
        if files:
            routes.append((spec, files))
    return routes


def _run_test_command(spec, worktree, changed):
    if "{changed_tests}" in spec["command"] and not related_pytest_targets(worktree, changed):
        # An empty target list would make pytest run everything.
        return False, TestDetail("no test file names the changed modules", REASON_NO_RELATED_TESTS)
    cmd = render_test_command(spec["command"], worktree, changed)
    try:
        rc, out = _run_shell(cmd, worktree)
    except subprocess.TimeoutExpired:
        return False, TestDetail(f"timed out after {TEST_TIMEOUT:g}s", REASON_TESTS_TIMED_OUT)
    except OSError as e:
        return False, TestDetail(str(e), REASON_TESTS_COULD_NOT_START)
    # The command goes last: not_applied_reason keeps the tail of this text.
    tail = f"{out[-700:]}\n$ {cmd}"
    not_started = spec.get("not_started_marker")
    if rc in (126, 127) or (rc != 0 and not_started and not_started in out):  # bash: not executable, not found
        return False, TestDetail(tail, REASON_TESTS_COULD_NOT_START)
    marker = spec.get("no_tests_marker")
    if rc == 0 and marker and marker in out:
        return False, TestDetail(marker, REASON_NO_RELATED_TESTS)
    return rc == 0, tail


def make_test_runner(repo):
    def run_tests(worktree, changed=()):
        routes = test_routes(repo, changed)
        if routes is None:
            cmd = resolve_test_command(worktree, repo)
            if not cmd:
                return False, TestDetail("no test command found", REASON_NO_TEST_COMMAND)
            routes = [({"command": cmd, "no_tests_marker": policy_value(repo, "no_tests_marker")}, changed)]
        elif not routes:
            return False, TestDetail("no test command covers the changed files", REASON_NO_RELATED_TESTS)
        detail = ""
        for spec, files in routes:
            ok, detail = _run_test_command(spec, worktree, files)
            if not ok:
                return False, detail
        return True, detail
    return run_tests


def default_apply_fix(task, worktree):
    """Headless build-runner for one Fix item. The worker guard confines edits to the worktree."""
    out = fact_answers.call_claude(
        BUILD_AGENT, {"task": task, "project_root": worktree,
                      "taskfile_basename": f"pr-revise-{task.get('id')}.json", "note": "Edit files only. Do not commit."},
        cwd=worktree)
    if not isinstance(out, dict):
        return {"files": None, "summary": ""}
    if out.get("status") not in (None, "done"):
        raise FixError(f"build-runner reported {out.get('status')}: {out.get('summary', '')}")
    files = out.get("files_touched")
    return {"files": files if isinstance(files, list) else None, "summary": out.get("summary", "")}


def _first_line(text, n):
    lines = (text or "").strip().splitlines()
    return lines[0][:n] if lines else ""


def _task(record, item):
    comment = record.get("comment") or ""
    head = _first_line(comment, 80)
    return {
        "id": record["comment_id"],
        "title": "Address review comment: " + head if head else "Address review comment",
        "type": "AFK",
        "description": f"Apply this reviewer's requested change. Keep the change minimal.\n\nComment:\n{comment}",
        "acceptance_criteria": ["The change the comment asks for is made.", "Tests pass."],
        "files": [(item or {})["path"]] if (item or {}).get("path") else [],
        "line": (item or {}).get("line"),
    }


def _commit_message(record):
    return "Address review feedback: " + (_first_line(record.get("comment"), 60) or "reviewer comment")


# ---------- the step ----------

def run_fixes(records, items, repo, pr, worktree, head_sha=None, run_id="", apply_fix=None,
              run_tests=None, events=None, switch_get=None):
    """Apply every Fix record. Mutates records (moved items: pile ask + evidence line).
    Returns {"status", "commits": [{comment_id, sha}], "asked": [...], "events": [...], ...}."""
    switch_get = switch_get or switch.get
    result = {"status": "done", "commits": [], "asked": [], "events": [], "worktree": None, "fix_ref": None}
    if switch_get(repo, "auto_fix") == switch.PAUSED:
        result.update(status="skipped", reason="auto_fix paused")
        return result
    pending = [r for r in records if r["pile"] == "fix"]
    if not pending:
        result["status"] = "nothing"
        return result
    apply_fix = apply_fix or default_apply_fix
    run_tests = run_tests or make_test_runner(repo)
    events = events or events_mod.emit
    by_id = {(i or {}).get("id"): i for i in items}

    def emit(etype, data):
        result["events"].append(etype)
        try:
            events(etype, repo, pr, run_id, head_sha, data)
        except Exception as e:  # noqa: BLE001 - an event failure must not undo local work
            result.setdefault("event_errors", []).append(f"{etype}: {e}")

    def drop(record, reason, code=None):
        demote(record, reason)
        entry = {"comment_id": record["comment_id"], "reason": reason}
        if code:
            entry["reason_code"] = code
        result["asked"].append(entry)

    def stop_for_edits(idx, paths):
        reason = "uncommitted edits appeared in the worktree; committing stopped"
        remaining = pending[idx:]
        for r in remaining:
            drop(r, reason)
        emit(events_mod.EDITS_APPEARED_MID_RUN, {"paths": paths, "moved_to_ask": [r["comment_id"] for r in remaining]})
        result["status"] = "stopped"

    work, temp, dirty_start = prepare_worktree(worktree, head_sha)
    result["worktree"] = work
    if dirty_start:
        emit(events_mod.STARTED_WITH_UNCOMMITTED_WORK,
             {"worktree": os.path.abspath(worktree), "fallback": "temporary detached copy"})
    # Untracked files a test run created. They stay on disk (the worktree may be the user's own
    # checkout, so nothing untracked is ever deleted) but no longer count as edits.
    artifacts = set()

    def edits():
        return [p for p in dirty_paths(work) if p not in artifacts]

    try:
        for idx, rec in enumerate(pending):
            before = edits()
            if before:
                stop_for_edits(idx, before)
                return result
            try:
                out = apply_fix(_task(rec, by_id.get(rec["comment_id"])), work) or {}
            except Exception as e:  # noqa: BLE001 - one item failing must not stop the others
                _revert(work, edits())
                drop(rec, f"fix could not be applied ({type(e).__name__}: {e})")
                continue
            changed = edits()
            blocked = [p for p in set(changed) | {_relativize(f, work) for f in out.get("files") or []}
                       if sensitive_path(p)]
            if blocked:  # checked before any test run or commit; covers untracked worker files
                _revert(work, changed)
                drop(rec, "the fix touched protected paths: " + ", ".join(sorted(blocked)))
                continue
            reported = out.get("files")
            if reported is not None:
                mine = {_relativize(f, work) for f in reported}
                extra = [p for p in changed if p not in mine]
                if extra:
                    stop_for_edits(idx, extra)
                    return result
            if not changed:
                drop(rec, "the fix made no change")
                continue
            snapshot = _fingerprint(work, changed)
            untracked_before = untracked_paths(work)
            ok, detail = run_tests(work, sorted(snapshot))
            # Files the test run itself creates (.coverage, snapshots) are untracked and new: they
            # are not user edits. Leave them in place and ignore them from here on; any other change
            # (a tracked file, or a fix file that moved) is still an edit that appeared mid-run.
            artifacts |= untracked_paths(work) - set(snapshot) - untracked_before
            now = edits()
            if now != sorted(snapshot) or _fingerprint(work, now) != snapshot:
                stop_for_edits(idx, now)
                return result
            if not ok:
                saved = save_failed_attempt(work, sorted(snapshot), pr, rec["comment_id"])
                if saved:
                    rec["failed_fix_commit"] = saved
                _revert(work, sorted(snapshot))
                code, text = not_applied_reason(detail)
                drop(rec, text, code)
                continue
            git(["add", "-A", "--"] + sorted(snapshot), work)
            # -c beats a worktree-local core.hooksPath; --no-verify skips pre-commit/commit-msg.
            git(["-c", "core.hooksPath=/dev/null", "commit", "-q", "--no-verify", "-m",
                 _commit_message(rec)], work)
            sha = git(["rev-parse", "HEAD"], work).stdout.strip()
            result["commits"].append({"comment_id": rec["comment_id"], "sha": sha})
            rec["evidence"].append(f"fix committed locally as {sha[:10]}; tests passed")
        return result
    finally:
        if temp:
            if result["commits"]:
                ref = f"refs/pr-revise/{pr}"
                git(["update-ref", ref, result["commits"][-1]["sha"]], worktree, check=False)
                result["fix_ref"] = ref
            git(["worktree", "remove", "--force", work], worktree, check=False)
            shutil.rmtree(work, ignore_errors=True)


def step(ctx):
    """DEFAULT_STEPS entry: ctx is the dict pipeline builds (records, items, repo, pr, worktree,
    head_sha, run_id, plus optional apply_fix/run_tests/events/switch_get)."""
    return run_fixes(ctx["records"], ctx["items"], ctx["repo"], ctx["pr"], ctx["worktree"],
                     ctx.get("head_sha"), ctx.get("run_id", ""), ctx.get("apply_fix"),
                     ctx.get("run_tests"), ctx.get("events"), ctx.get("switch_get"))
