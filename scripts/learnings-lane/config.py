#!/usr/bin/env python3
"""Single config block for the learnings lane.

Every limit the lane uses lives here and nowhere else. Other modules import from this file;
they never restate a value.

CLI:  config.py show [key]   print the whole block as JSON, or one value.
      config.py state-dir    print the lane state dir (LANE_STATE_DIR, else LEARNINGS_LANE_HOME, else default).
"""
import argparse
import errno
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# --- the config block -------------------------------------------------------

# Lane PRs carry this label; their head branch is LANE_BRANCH_PREFIX + target.
LANE_LABEL = "learnings-lane"
LANE_BRANCH_PREFIX = "learnings-lane/"
# Event name of the changes-requested comment records in lane-events.jsonl; usage/correction-rate.py reads it to count them.
CHANGES_REQUESTED_EVENT = "changes_requested_processed"
QUOTE_MIN = 12  # fewest non-whitespace characters an applied_quote may have to count as evidence
# PR 161 was squash merged. repoint_pr161.py moves its learning rows from the squash sha to the apply commits behind it,
# and lane_writeback still counts those rows as part of the squash's change record when that change is reverted.
PR161_SQUASH_SHA = "cbf14a4fd20e8d837666477740a2fe47cc2a3d8d"
PR161_APPLY_COMMITS = ("e3251586", "8959fa46", "49cb8eaf", "792e60c2")
SQUASH_APPLY_COMMITS = {PR161_SQUASH_SHA: PR161_APPLY_COMMITS}  # {change record merged_sha: apply commit sha prefixes}
# An applied row stamped with applied_at and still without a change record this many days later goes back to captured.
APPLIED_AGE_OUT_DAYS = 7
# A lane PR closed for a process reason (e.g. a test close) carries this label, or its close comment starts with
# PROCESS_CLOSE_PREFIX. Rejected rows backfilled from such a PR are flagged pr_process_close and left out of the lane rates.
PROCESS_CLOSE_LABEL = "process-close"
PROCESS_CLOSE_PREFIX = "[process]"
# The lane's own scripts (repo-relative) are a target of their own: LANE_TARGET (improves_type LANE_TARGET_TYPE, resolved
# to the files under that directory by validator_stage.type_paths).
LANE_TARGET = "lane-scripts"
LANE_TARGET_TYPE = "process"
LANE_SCRIPTS_PREFIX = "claude-code-shared/scripts/learnings-lane/"
# Every unattended `claude -p` (validator, drafter, splitter, split checker) gets only read tools; anything else
# is denied outright (dontAsk never prompts, never falls back to the worktree's settings.local.json allow rules).
CLAUDE_RESTRICT_ARGS = [
    "--allowedTools", "Read,Grep,Glob",
    "--disallowedTools", "Bash,Edit,Write,NotebookEdit,WebFetch,WebSearch,Task,Agent",
    "--permission-mode", "dontAsk",
]
# Judge runs get no tools at all: a judge decides from its prompt alone, so it has nothing to read (ADR-0009: a judge
# never sees SKILL.md or learnings). Every tool, Read/Grep/Glob included, is denied.
BENCHMARK_JUDGE_CLAUDE_ARGS = [
    "--disallowedTools", "Read,Grep,Glob,Bash,Edit,Write,NotebookEdit,WebFetch,WebSearch,Task,Agent,mcp__*",
    "--permission-mode", "dontAsk",
]
# A benchmark that fails to score is retried until it has made this many attempts in all, then left alone.
BENCHMARK_MAX_ATTEMPTS = 2
# learnings_push: total pushes (first plus fetch/rebase/push retries).
MAX_PUSH_ATTEMPTS = 3
# learnings_push: seconds for fetch/push; an unattended job must never hang.
PUSH_NET_TIMEOUT_SECONDS = 120
# learnings_push: the only files it commits and pushes (repo-relative). Anything else staged, or an unpushed commit
# touching anything else, makes it refuse.
PUSH_ALLOWLIST = (
    "claude-code-shared/learnings/unified-learnings.jsonl",
    "claude-code-shared/learnings/lane-events.jsonl",
    "claude-code-shared/learnings/lane-target-attempts.json",
    "claude-code-shared/learnings/lesson-groups-filed.json",
    "claude-code-shared/learnings/regression-runs.jsonl",
)
# learnings_push: unpushed commits at or above this count are reported as a backlog warning (digest log, metrics line).
# A backlog only grows while fetch works but push keeps failing (auth, branch protection, pre-receive, timeout).
PUSH_BACKLOG_WARN = 10
# learnings_push: files/commits named in a message.
MAX_LISTED = 5
# learnings_push: sha chars shown in messages.
SHORT_SHA_LEN = 10
# `gh ... --limit` value.
# 40 is the largest tested value the GraphQL node limit (500,000) accepts for the write-back query, which asks
# for comments and commits per PR. 50 and above are rejected.
GH_LIST_LIMIT_ALL_PRS = 40
# Seconds for a gh call; an unattended job must never hang.
GH_TIMEOUT_SECONDS = 60

# --- after-merge skill benchmark (lane_benchmark) -----------------------------
# improve-skill-benchmarks runs on a merged target at the merge commit's parent (before) and at the merge commit
# (after). The after score dropping by at least this many points (0-100 scale) is flagged in the digest with a
# revert path; a smaller dip is judge noise and not flagged.
BENCHMARK_DROP_POINTS = 5
# Per-PR before/after records, kept in the lane state dir (local, never committed), newest PR numbers only.
BENCHMARK_FILE = "benchmarks.json"
# Characters of a commit sha shown in digests and benchmark output.
SHORT_SHA_WIDTH = 10
# Noise floor: a skill's drop threshold is the larger of BENCHMARK_DROP_POINTS or twice the spread of CALIBRATION_RUNS
# scores of one commit. It is re-measured only after the skill's scenario count grew by CALIBRATION_GROWTH or more.
CALIBRATION_RUNS = 3
CALIBRATION_GROWTH = 3
# A partial benchmark run still scores when at least this share of its test cases finished (in both runs, for a
# before/after pair). Below it the run is an error: too few cases to compare.
BENCHMARK_MIN_COVERAGE = 0.8
# Lock file (in the lane state dir) held by each background commit benchmark, so they run one at a time.
BENCHMARK_RUN_LOCK = "benchmark-run"
# Pending session benchmarks (in the lane state dir): {skill: {"base", "head", "repo"}}, written by each apply and
# flushed once per session by `interactive_run.py benchmark`.
BENCHMARK_PENDING_FILE = "benchmark-pending.json"
BENCHMARK_RECORDS_CAP = 200
# One benchmark run (a headless claude -p of the skill, in a throwaway worktree) is killed after this long.
BENCHMARK_TIMEOUT_SECONDS = 1800
# Each PR costs two runs (up to 2 * BENCHMARK_TIMEOUT_SECONDS). One benchmark pass
# scores at most this many PRs and starts no new PR once BENCHMARK_PASS_BUDGET_SECONDS of benchmarking has elapsed. The
# rest are deferred (kept in the benchmark state file) and scored by a later pass.
MAX_BENCHMARKS_PER_PASS = 2
BENCHMARK_PASS_BUDGET_SECONDS = 3600
# Tools for a benchmark run without the full workflow: read-only, Agent and Task denied, MCP denied.
# The full-workflow run (Agent allowed, Bash/Edit/Write allowed inside the throwaway worktree only) is built by
# subagent_safety_check.full_workflow_args, and only while the subagent safety record (SUBAGENT_SAFETY_RECORD_FILE)
# says pass for these exact args. See claude-code-shared/docs/adr/0010-benchmark-runs-cover-the-whole-workflow.md.
BENCHMARK_CLAUDE_ARGS = [
    "--allowedTools", "Read,Grep,Glob",
    "--disallowedTools", "Bash,Edit,Write,NotebookEdit,WebFetch,WebSearch,Task,Agent,mcp__*",
    "--permission-mode", "dontAsk",
]

# Subagent safety check (subagent_safety_check.py): its result record and, when the CLI deny list does not carry into a
# subagent, the settings file holding the deny rules; both in the lane state dir (local, never committed).
SUBAGENT_SAFETY_RECORD_FILE = "subagent-safety-check.json"
SUBAGENT_DENY_SETTINGS_FILE = "subagent-deny-settings.json"

# --- skill eligibility and correction kinds (eval_eligibility.py) --------------------------------------------
# A skill gets an eval once it has this many usable (status not "invalid") corrections in unified-learnings.jsonl.
EVAL_ELIGIBLE_MIN_CORRECTIONS = 10
# A correction kind applies to an eligible skill once it has this many real corrections of that kind.
KIND_APPLY_MIN_CORRECTIONS = 3
# One-way eligibility: skills that ever reached the bar are recorded in this file (lane state dir, local); a skill
# listed there stays eligible even if corrections are later marked invalid.
EVAL_ELIGIBILITY_FILE = "eval-eligibility.json"
# Pending suite-compaction proposals awaiting the user's y/n (suite_compaction.py), in the lane state dir.
COMPACTION_PROPOSALS_FILE = "compaction-proposals.json"

# --- held-out split (eval_case.py, eval_score.py) -----------------------------------------------------------
# About this share of the test cases of each correction kind are held out; the side is fixed when a case is added.
HELD_OUT_SHARE = 0.4
# The score report flags overfit when the held-out score is below the tuning score by more than this (score points, 0 to 1).
HELD_OUT_GAP = 0.15

# --- regression suite queue (regression_queue.py) ---------------------------------------------------------
# A queued skill's suite is due after this many hours with no change to the skill, or after REGRESSION_MAX_QUEUED_DAYS days
# queued whichever comes first; once run it is not due again for REGRESSION_MIN_GAP_HOURS (at most once per skill per day).
REGRESSION_QUIET_HOURS = 24
REGRESSION_MAX_QUEUED_DAYS = 3
REGRESSION_MIN_GAP_HOURS = 24
# Runs (claims and results) are rows in this file under learnings/, pushed to git so any machine reads them.
REGRESSION_RUNS_FILE = "claude-code-shared/learnings/regression-runs.jsonl"

# --- models ---------------------------------------------------------------------
# Every lane model call passes one of these to `claude --model` explicitly; no call relies on the CLI default and no
# lane code hard-codes a model string. OPUS_MODEL is the id the repo's tiering already uses for deep reasoning (the T4
# tier in resources/model-tiers.json). Each step has its own constant so one step can be downgraded by editing one line.
OPUS_MODEL = "opus"
SONNET_MODEL = "sonnet"
HAIKU_MODEL = "haiku"
# requirement_split: splits a learning into requirements, and checks that split.
SPLITTER_MODEL = OPUS_MODEL
SPLIT_CHECKER_MODEL = OPUS_MODEL
# mistake_grouping: groups a skill's learnings by mistake, and the separate checker that rejects a group merging two mistakes.
MISTAKE_GROUPER_MODEL = SONNET_MODEL
MISTAKE_CHECKER_MODEL = SONNET_MODEL
# mistake_grouping: grouper calls per request (the second gets the first's errors fed back), and how many times a group the
# checker rejects is split and re-checked before it falls back to one group per learning.
MISTAKE_GROUP_ATTEMPTS = 2
MISTAKE_SPLIT_ROUNDS = 2
# validator_stage: the per-learning validator and the draft of the fix.
VALIDATOR_MODEL = OPUS_MODEL
DRAFTER_MODEL = OPUS_MODEL
# eval_case: drafts the test case (a scenario plus assertions) proposed beside the diff for a skill with an eval.json.
TEST_CASE_MODEL = SONNET_MODEL
# eval_rebuild: drafts the assertions of a test case (per-group and general).
ASSERTION_DRAFT_MODEL = SONNET_MODEL
# eval_rebuild: the calibration pass; Opus because calibration is where judgment quality matters most.
CALIBRATION_MODEL = OPUS_MODEL
# null_target_retry: the owner pass proposer and its independent judge (two separate calls).
OWNER_PROPOSER_MODEL = OPUS_MODEL
OWNER_JUDGE_MODEL = OPUS_MODEL
# lane_benchmark: the before/after skill benchmark run.
# BENCHMARK_MODEL runs the simulator (the skill on a test case); BENCHMARK_JUDGE_MODEL runs each judge vote.
# Defaults come from the skill benchmark pilot findings (Haiku judges); tune them from measured pilot numbers.
BENCHMARK_MODEL = OPUS_MODEL
BENCHMARK_JUDGE_MODEL = HAIKU_MODEL
# fix_commit_matcher: asks, per unapplied or stale learning, which commit of the skill's history (if any) fixed it. Cheap on purpose.
FIX_COMMIT_MATCHER_MODEL = HAIKU_MODEL
# fix_commit_matcher: commits of a skill's files shown to the model per learning (the earliest ones made after the
# learning was captured), and characters of each commit's added lines.
FIX_COMMIT_MAX_COMMITS = 40
FIX_COMMIT_DIFF_CHARS = 2500
# backfill_correction_kinds: picks a kind for every learning that has none or is unsorted. Cheap on purpose.
CORRECTION_KIND_MODEL = HAIKU_MODEL
# backfill_correction_kinds: example learnings shown per kind in the summary.
CORRECTION_KIND_EXAMPLES = 3

# --- typed drafter ----------------------------------------------------------------
# requirement_drafter.py: the drafter answers one requirement with edit, already_present or cannot_do. A cannot_do
# result must carry one of these codes; any other code is a failure. Lists the closed set shown to the drafter.
CANNOT_DO_REASONS = (
    "conflicts_with_existing_text",  # applying it would contradict text the file already holds
    "no_place_to_put_it",           # the file has no section where the requirement belongs
    "needs_human_decision",         # more than one reasonable edit and the choice is not the drafter's
    "outside_this_file",            # the requirement belongs in a different file
    "requirement_unclear",          # the requirement text does not say what to change
)
# A bad old_text match is sent back to the drafter this many times, with the script's error, before the
# requirement is not_done.
DRAFT_MATCH_RETRIES = 1

# Prefix of the throwaway run dirs lane_benchmark makes under the temp dir.
RUN_DIR_PREFIX = "lane-benchmark-"

# The unified learnings file (claude-code-shared/learnings/unified-learnings.jsonl). Its parent is the learnings dir that
# kept modules fall back to when neither a dir argument nor LOG_LEARNING_DEST names one.
UNIFIED = Path(__file__).resolve().parent.parent.parent / "learnings" / "unified-learnings.jsonl"

# --- lane state dir ---
# Local (per machine) lane state, never committed: digest log, exit bar, benchmark and skill-growth files all live in
# the one dir state_dir() returns. ~ in the default is expanded there.
DEFAULT_STATE_DIR = "~/.local/state/learnings"


def state_dir():
    """The one lane state dir: LANE_STATE_DIR env, else LEARNINGS_LANE_HOME env, else DEFAULT_STATE_DIR.

    Read from the environment on every call (never cached at import) so a test override is honoured.
    Every module and script resolves the state dir through this function (shell: `config.py state-dir`)."""
    raw = os.environ.get("LANE_STATE_DIR") or os.environ.get("LEARNINGS_LANE_HOME") or DEFAULT_STATE_DIR
    return os.path.expanduser(raw)


def ensure_private_dir(path):
    """mkdir -p path; a directory created here is 0700 (the leaf; parents made on the way get the default mode).

    A pre-existing dir is left exactly as it is (it may be the user's own, with a mode they chose); only the
    local, never-committed lane state files are meant to go in a dir this makes. Returns path as a Path."""
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)  # mode applies only to the leaf this call creates
    return path


def write_private_atomic(path, data):
    """Write data (str or bytes) to path atomically with mode 0600; returns path as a Path.

    Temp file in the same dir (mkstemp is 0600; fchmod makes that explicit, whatever the umask), then os.replace.
    os.replace swaps the directory entry, so a symlink (or an older 0644 file) at path is replaced by a fresh
    0600 regular file and the symlink's target is never opened or written. The dir is created via
    ensure_private_dir. The temp file is removed and the OSError re-raised on failure (callers that must not
    crash catch it)."""
    path = Path(path)
    ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def open_private_append(path):
    """Open path for text append as a 0600 file; never follows a symlink.

    O_NOFOLLOW: a symlink in path's place raises OSError(ELOOP) instead of being written through. A file an
    older version made with a looser mode is tightened to 0600 (fchmod). The dir is created via
    ensure_private_dir. The caller closes the returned file (use `with`)."""
    path = Path(path)
    ensure_private_dir(path.parent)
    try:
        fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise OSError(errno.ELOOP, f"refusing to append to {path}: it is a symlink") from e
        raise
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        pass  # tightening is best effort; the append itself is what matters
    return os.fdopen(fd, "a", encoding="utf-8")


def log_event(path, event):
    """Append one JSON line (event plus a UTC ts) to the events file at path, creating its dir.

    The one definition lane_writeback.py uses (it loads this module already)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(dict(event, ts=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))) + "\n")


def trim_jsonl(path, max_bytes, keep_bytes):
    """Cap an append-only JSONL file: when it is over max_bytes, keep its newest whole lines within keep_bytes.

    Cheap when under the cap: one stat, no read. Over the cap: read only the last keep_bytes, drop a first line
    the cut landed in, write the rest to a temp file in the same dir and os.replace it over path, so a reader (or
    a crash) sees the old file or the new one, never a partial. The temp file is untracked and removed on error;
    the safety check ignores untracked files. File mode is kept. Returns True when it trimmed. Never raises: a
    failed trim leaves the file as it was and the next call tries again.

    NOT safe against a concurrent appender: a line appended between the read and the replace is lost. Call it
    only where nothing else writes the file."""
    path = Path(path)
    tmp = None
    try:
        size = path.stat().st_size
        if size <= max_bytes:
            return False
        with path.open("rb") as f:
            start = max(size - keep_bytes, 0)
            f.seek(start)
            data = f.read()
            if start > 0:
                f.seek(start - 1)
                if f.read(1) != b"\n":  # the cut landed mid-line: drop the partial first line
                    nl = data.find(b"\n")
                    data = data[nl + 1:] if nl >= 0 else b""
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        os.chmod(tmp, path.stat().st_mode & 0o7777)
        os.replace(tmp, path)
        return True
    except OSError:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return False


def _run_plain(cmd, **kw):
    # Looks subprocess.run up at call time so a test patching subprocess.run still takes effect.
    return subprocess.run(cmd, capture_output=True, check=False, **kw)


def git_run(repo, *args, timeout=60, runner=None, timeout_secs_in_message=False):
    """Run `git *args` in repo: no terminal prompt, a timeout becomes a 124 CompletedProcess, never an exception.

    The one definition learnings-push.py wraps as _git. runner(cmd, cwd=, env=, text=, timeout=) runs the command; the
    default is subprocess.run, a caller may pass procgroup.run_killpg so a hung git's whole process group dies.
    timeout_secs_in_message keeps each caller's own timeout wording."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        return (runner or _run_plain)(["git", *args], cwd=str(repo), env=env, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        note = f" after {timeout}s" if timeout_secs_in_message else ""
        return subprocess.CompletedProcess(args, 124, "", f"git {args[0]} timed out{note}")


def oneline(proc):
    """A finished process's stderr (else stdout) squeezed to one line; `exit N` when both are empty."""
    text = (proc.stderr or proc.stdout or "").strip()
    return " ".join(text.split()) or f"exit {proc.returncode}"


def lane_target(head):
    """Target named by a lane head branch (LANE_BRANCH_PREFIX stripped); a branch without the prefix comes back unchanged."""
    return head[len(LANE_BRANCH_PREFIX):] if head.startswith(LANE_BRANCH_PREFIX) else head


def read_json(path):
    """Parsed JSON from path, or None when the file is missing, unreadable or not valid JSON."""
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def read_jsonl(path, dicts_only=False):
    """Rows of a jsonl file. Blank and unparseable lines are skipped; dicts_only also drops rows that are not objects."""
    rows = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not dicts_only or isinstance(row, dict):
            rows.append(row)
    return rows


# --- error text for the pushed events file ---
_URL_USERINFO_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")
_GH_TOKEN_RE = re.compile(r"\bgh[pousr]_[A-Za-z0-9_]+")
_GH_PAT_RE = re.compile(r"\bgithub_pat_[A-Za-z0-9_]+")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[^\s'\"]+")
_KEYED_SECRET_RE = re.compile(
    r"(?i)\b((?:access_|auth_|api_|private_)?(?:token|password|passwd|secret|api_?key)\s*[=:]\s*)[^\s&'\"]+")
_HOME_REST_RE = re.compile(r"~(?:/[\w.@+%-]+)*")
_ABS_PATH_RE = re.compile(r"(?<![\w:/.~-])/(?:[\w.@+%-]+/)*[\w.@+%-]*[\w@+%-]")


def redact(text):
    """Strip home-dir and absolute paths, URL userinfo and credential-looking tokens from error text."""
    t = str(text)
    t = _URL_USERINFO_RE.sub(r"\1<redacted>@", t)
    t = _GH_TOKEN_RE.sub("<redacted>", t)
    t = _GH_PAT_RE.sub("<redacted>", t)
    t = _BEARER_RE.sub("Bearer <redacted>", t)
    t = _KEYED_SECRET_RE.sub(r"\1<redacted>", t)
    home = os.path.expanduser("~")
    if home and home != "/":
        t = t.replace(home, "~")
    t = _HOME_REST_RE.sub("<path>", t)
    return _ABS_PATH_RE.sub("<path>", t)


def safe_error(text):
    """Redacted and length-capped error text, safe for lane-events.jsonl (pushed to main)."""
    return redact(text)[:EVENT_ERROR_MAX_CHARS]


# Longest error text (chars) written to a lane-events.jsonl record (that file is pushed to main).
EVENT_ERROR_MAX_CHARS = 500

# --- digest log (tick_record.append_digest) ---
# Lives in the lane state dir (config.state_dir()); local, never committed.
# Digest log: the metrics line and other digest lines, timestamped, appended (the post-merge hook writes the metrics line).
DIGEST_LOG_FILE = "digest.log"
# The digest log is trimmed to its newest whole lines whenever it would pass this many bytes.
DIGEST_LOG_MAX_BYTES = 256 * 1024
# Exit bar (exit_bar): consecutive clean merged PRs. EXIT_BAR_PIPELINE is the marker for the current pipeline; a count
# file written under another marker is ignored, so a new pipeline restarts at zero.
EXIT_BAR_PIPELINE = "applied-quote-v1"
EXIT_BAR_TARGET = 10
EXIT_BAR_FILE = "exit-bar.json"
# Failed merge-check memo (lane_writeback): "<learning id>@<merge sha>@<base sha>" keys whose quote check already failed, so later
# runs skip the git calls for that pair. Lives in the lane state dir; a missing or corrupt file means re-check.
FAILED_CHECKS_FILE = "writeback-failed-checks.json"
# Null-target retry (null_target_retry): a row costs a proposer call and a judge call, so one pass tries at most this many
# rows that have candidate skills; the rest wait for the next pass.
NULL_TARGET_RETRY_MAX_ROWS = 20
# Memo of rows already tried: {learning id: [candidate skills tried]}. A row is not tried again until its candidates differ.
# Lives in the lane state dir; a missing or corrupt file means every row is tried again.
NULL_TARGET_RETRIED_FILE = "null-target-retried.json"
# Owner pass (interactive_run triage, on null_target_retry): an untargeted row's candidates are these gate-class skills, the
# gates that should catch a bug class, instead of the session's skills_run. A candidate in skills_run is tried first.
OWNER_PASS_GATE_SKILLS = ("to-seed", "to-tasks", "tdd", "build-code", "pr-code-review")
# Post-merge metrics line (lane_status --metrics-line, appended to the digest log by the post-merge hook). Skill growth is
# kept in the lane state dir (local, never committed): one entry per run holding every skill's word count, newest runs only.
SKILL_GROWTH_FILE = "skill-growth.json"
SKILL_GROWTH_RUNS_CAP = 200
# The metrics line names at most this many PRs or skills per group and then says "+N more", so it stays one readable line.
METRICS_LIST_MAX = 5
# A skill is scorable when its eval.json (skills/improve-skill-benchmarks/runs/<skill>/eval.json) holds at least this many
# scenarios. A merged learning PR into a scorable skill can be scored and gets a test case proposed beside its diff. The
# one-scenario stubs (run-tasks, run-task-followups, tasks-to-linear) and skills with no eval.json fall out by this rule.
# The post-merge digest and the session-start line remind about merged learning PRs into scorable skills until each has a
# score (or an "unscored" entry) in the benchmark state file.
MIN_SCORABLE_SCENARIOS = 5
EVAL_RUNS_SUBPATH = ("skills", "improve-skill-benchmarks", "runs")
# A regression suite raises a compaction proposal when the median of its last COMPACTION_RUNS run times passes
# COMPACTION_MEDIAN_MINUTES, or it holds more than COMPACTION_MAX_CASES test cases, whichever comes first.
COMPACTION_RUNS = 3
COMPACTION_MEDIAN_MINUTES = 30
COMPACTION_MAX_CASES = 100


def load_benchmark_doc(skill, shared_root=None):
    """Parsed eval.json of skill, or None when the name is not a plain directory name or the file is missing, unreadable
    or malformed. shared_root defaults to the claude-code-shared directory this file lives in."""
    if not isinstance(skill, str) or not skill or skill in (".", "..") or "/" in skill or "\\" in skill:
        return None
    root = Path(shared_root) if shared_root else Path(__file__).resolve().parent.parent.parent
    try:
        return json.loads(root.joinpath(*EVAL_RUNS_SUBPATH, skill, "eval.json").read_text())
    except (OSError, ValueError):
        return None


def retired(skill, shared_root=None):
    """True when skill's eval.json carries "retired": true (the literal true, nothing else). A retired eval keeps its
    files and history but is never scorable: no benchmark, noise-floor run or test case is started for it."""
    doc = load_benchmark_doc(skill, shared_root)
    return isinstance(doc, dict) and doc.get("retired") is True


def scorable(skill, shared_root=None):
    """True when skill's eval.json has MIN_SCORABLE_SCENARIOS or more scenarios and is not retired. A missing,
    unreadable or malformed eval.json, or a skill name that is not a plain directory name, is not scorable.
    shared_root defaults to the claude-code-shared directory this file lives in."""
    doc = load_benchmark_doc(skill, shared_root)
    if not isinstance(doc, dict) or doc.get("retired") is True:
        return False
    scenarios = doc.get("scenarios")
    return isinstance(scenarios, list) and len(scenarios) >= MIN_SCORABLE_SCENARIOS


# The claude binary is an absolute path (a background process does not read .zshrc).
# LEARNINGS_LANE_CLAUDE_BIN swaps it (tests).
CLAUDE_BIN = os.environ.get("LEARNINGS_LANE_CLAUDE_BIN") or os.path.expanduser("~/.local/bin/claude")


def block():
    return {k: v for k, v in globals().items() if k.isupper()}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sh = sub.add_parser("show")
    sh.add_argument("key", nargs="?")
    sub.add_parser("state-dir", help="print the lane state dir (config.state_dir())")
    args = ap.parse_args(argv)
    if args.cmd == "state-dir":
        print(state_dir())
        return 0
    config_block = block()
    if args.key:
        if args.key not in config_block:
            print(f"unknown key: {args.key}", file=sys.stderr)
            return 1
        print(json.dumps(config_block[args.key], default=str))
    else:
        print(json.dumps(config_block, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
