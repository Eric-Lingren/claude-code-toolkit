#!/usr/bin/env python3
"""Single config block for the pr-revise watcher.

Every path the watcher family uses lives here and nowhere else. Other modules
import from this file; they never restate a value.

CLI:  config.py show [key]   print the whole block as JSON, or one value.

Test hook: PR_REVISE_WATCHER_HOME relocates the state directory (switch file + log).
"""
import argparse
import json
import os
import threading
import sys
from datetime import time

# The shared watcher core lives next to this folder; importing config puts it on sys.path.
CORE_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "watcher-core"))
if CORE_DIR not in sys.path:
    sys.path.insert(0, CORE_DIR)
# Hours shared by every watcher live in the sibling watcher-settings folder.
SETTINGS_DIR = os.path.normpath(os.path.join(CORE_DIR, "..", "watcher-settings"))
if SETTINGS_DIR not in sys.path:
    sys.path.insert(0, SETTINGS_DIR)

from watcher_identity import WatcherIdentity  # noqa: E402
from watcher_hours import (  # noqa: E402,F401
    ACTIVE_WEEKDAYS, ACTIVE_WINDOW_END, ACTIVE_WINDOW_START, MANUAL_RUN_MINUTES,
    OFFICE_HOURS_END, OFFICE_HOURS_START, TIMEZONE, WEEKDAYS,
)

# What this watcher is called to the shared core: state dir, env-hook prefix
# (PR_REVISE_WATCHER_*), launchd label and the worker guard flag.
IDENTITY = WatcherIdentity(
    name="pr-revise-watcher", label="local.pr-revise-watcher", worker_env_flag="PR_REVISE_WORKER",
)

STATE_DIR = IDENTITY.state_dir()
# Per-repo switch file and its change log (contract: contracts/pr-revise-switch-contract.md).
SWITCH_FILE = os.path.join(STATE_DIR, "switch.json")
SWITCH_LOG = os.path.join(STATE_DIR, "switch-log.jsonl")
SWITCH_LOCK = os.path.join(STATE_DIR, "switch.lock")
SWITCH_SCHEMA = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..", "..", "contracts", "pr-revise-switch-schema.json",
)
# Adversary step log: one JSON row per skip, refutation, verdict and outcome.
ADVERSARY_LOG = os.path.join(STATE_DIR, "adversary-log.jsonl")
# Decision log (contract: contracts/pr-revise-decision-log-contract.md).
DECISION_LOG = os.path.join(STATE_DIR, "decision-log.jsonl")
DECISION_LOG_SCHEMA = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..", "..", "contracts", "pr-revise-decision-log-schema.json",
)
# Safety monitor thresholds: one file, no flags (contracts/pr-revise-safety-thresholds.json).
SAFETY_THRESHOLDS = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..", "..", "contracts", "pr-revise-safety-thresholds.json",
)
SAFETY_THRESHOLDS_SCHEMA = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..", "..", "contracts", "pr-revise-safety-thresholds-schema.json",
)
# Benchmark case store (jsonl; see benchmark.py).
BENCHMARK_FILE = os.path.join(STATE_DIR, "benchmark.jsonl")
# Packet review-state index (contract: packet_status.py header).
PACKET_INDEX = os.path.join(STATE_DIR, "packet-index.json")
# Own run limit for the pr-revise worker (not shared with the review watcher).
RUN_TIMEOUT_MINUTES = 30
# Per-call limit on each gh subprocess in collect.py; a hung call must not stall the tick.
GH_TIMEOUT_SECONDS = 60
# Commenter trust: only these GitHub author_association values may reach the Fix pile. Anything
# else (including a missing value) is forced to Ask by the pipeline.
TRUSTED_AUTHOR_ASSOCIATIONS = ("OWNER", "MEMBER", "COLLABORATOR")
# Bot logins trusted like a collaborator. Empty by default: no bot reaches Fix unless listed.
TRUSTED_BOT_LOGINS = ()
# launchd StartInterval of the watcher tick. The tick exits cheaply unless work is due
# (watcher.due_reason), so a short interval costs no GitHub calls.
CHECK_INTERVAL_MINUTES = 2
# How often the GitHub poll runs for idle PRs.
POLL_INTERVAL_MINUTES = 5
# Active hours, office hours, WEEKDAYS and MANUAL_RUN_MINUTES come from watcher-settings/watcher_hours.py.
# Pinned cmux workspace and its sidebar pill (shows runs in progress).
WORKSPACE_TITLE = "🐝 Revise Queue"
# Earlier titles. workspace.ensure() renames a workspace still carrying one.
LEGACY_WORKSPACE_TITLES = ("Revise Inbox", "PR Revise Watcher")
# Our workspace sits directly after this one when present (the review watcher pins itself at the top).
# Matched as a substring, so it holds with or without the emoji.
ANCHOR_WORKSPACE_TITLE = "Review Queue"
PILL_KEY = "pr-revise-runs"
READY_PILL_KEY = "pr-revise-ready"
# Written by runs-view.sh at start (pid + start time); workspace.ensure() reads it to tell a
# running view from a workspace cmux restored as a plain shell.
VIEW_PID_FILE = os.path.join(STATE_DIR, "view.pid")
# Per-PR run state (one live run per PR; comments that arrive mid-run wait for the next round).
STATE_PATH = os.path.join(STATE_DIR, "state.json")
# repo-policy.json decides eligibility (policy entry + local checkout) and the Claude profile.
# Env PR_REVISE_WATCHER_POLICY swaps the file (tests).
REPO_POLICY_PATH = os.environ.get("PR_REVISE_WATCHER_POLICY") or os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "resources", "repo-policy.json"))
# Worker guard hook, wired into every headless claude call through --settings.
GUARD_HOOK = os.path.normpath(os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "..", "hooks", "pr-revise-worker-guard.sh"))
WORKER_SETTINGS = os.environ.get("PR_REVISE_WORKER_SETTINGS") or os.path.join(
    STATE_DIR, "worker-settings.json")
# The `wt` worktree engine, used to give a run the PR head branch's worktree.
WORKTREE_ENGINE = IDENTITY.env("WORKTREE_ENGINE") or os.path.expanduser("~/.dotfiles/.scripts/worktree")
# fnm's default node, put on the worker's PATH so node-based hooks work under launchd.
NODE_BIN_DIR = os.path.join(
    os.environ.get("FNM_DIR") or os.path.expanduser("~/.local/share/fnm"), "aliases", "default", "bin")
# Claude profile directory per repo-policy account.
ACCOUNT_CONFIG_DIRS = {"cco": os.path.expanduser("~/.cco"), "cch": os.path.expanduser("~/.cch")}
# Event log for the worker's run events (names live in revise_events.py).
EVENT_LOG = os.path.join(STATE_DIR, "events.jsonl")
# Per-run artifacts (packet, steps log, run.json) live under here unless --run-dir is given.
RUNS_DIR = os.path.join(STATE_DIR, "runs")
# A watcher-launched run keeps its supervision files (run.json with the pid) in <run dir> and passes
# <run dir>/out as the pipeline's --run-dir, so the pipeline result (run.json, packet.json,
# collect.json, ...) lives there. A manual run's pipeline dir is the run dir itself.
PIPELINE_SUBDIR = "out"


def pipeline_dir(run_dir):
    """Where the pipeline wrote its result for this run dir: <run dir>/out for a watcher run,
    else the run dir itself. The one resolver for review_session, benchmark, report, runs_view."""
    out = os.path.join(run_dir, PIPELINE_SUBDIR)
    return out if os.path.isdir(out) else run_dir
# The real claude binary. The interactive shell `claude` is an alias that only prints a message,
# so headless steps need an absolute path. Env PR_REVISE_CLAUDE_BIN overrides it.
CLAUDE_BIN_DEFAULT = os.path.expanduser("~/.local/bin/claude")


def claude_bin():
    """Binary for every headless claude call: PR_REVISE_CLAUDE_BIN, then the older
    REPLY_DRAFTS_CLAUDE_BIN alias, then CLAUDE_BIN_DEFAULT. Read at call time so tests can stub it."""
    return (os.environ.get("PR_REVISE_CLAUDE_BIN") or os.environ.get("REPLY_DRAFTS_CLAUDE_BIN")
            or CLAUDE_BIN_DEFAULT)


def gh_bin():
    """The gh binary for every gh call. Env PR_REVISE_WATCHER_GH overrides it (test hook)."""
    return os.environ.get("PR_REVISE_WATCHER_GH", "gh")


def policy_entry(repo, policy_path=None):
    """The repo-policy.json entry for Org/Repo, or None."""
    try:
        with open(policy_path or REPO_POLICY_PATH) as fh:
            entry = json.load(fh).get(repo)
    except (OSError, ValueError, AttributeError):
        return None
    return entry if isinstance(entry, dict) else None


def account_config_dir(repo, policy_path=None):
    """CLAUDE_CONFIG_DIR for a repo's policy account (cco -> ~/.cco, cch -> ~/.cch), else None."""
    entry = policy_entry(repo, policy_path) or {}
    return ACCOUNT_CONFIG_DIRS.get(entry.get("account"))


# What the claude calls of this process run as: set once by pipeline.run (the worker's env
# supplies the same values otherwise), read by every headless call through claude_cmd / claude_env.
_WORKER_CONTEXT = {}


def set_worker_context(repo=None, worktree=None, allowed_dirs=(), policy_path=None):
    _WORKER_CONTEXT.clear()
    _WORKER_CONTEXT.update(repo=repo, worktree=worktree, allowed_dirs=list(allowed_dirs),
                           policy_path=policy_path)


def write_worker_settings(path=None):
    """settings.json that wires the guard as a PreToolUse hook. Hooks are only proven to fire
    in headless `claude -p` when given through --settings (see hook-probe.sh)."""
    path = path or WORKER_SETTINGS
    settings = {"hooks": {"PreToolUse": [{"matcher": "", "hooks": [
        {"type": "command", "command": f'bash "{GUARD_HOOK}"'}]}]}}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"  # unique per thread: comment workers call this concurrently
    with open(tmp, "w") as fh:
        json.dump(settings, fh)
    os.replace(tmp, path)
    return path


def claude_cmd(*args):
    """argv of one headless claude call: absolute binary, the args, and --settings wiring."""
    return [claude_bin(), *args, "--settings", write_worker_settings()]


def claude_env(base=None, repo=None, worktree=None, allowed_dirs=None, policy_path=None):
    """Environment of one headless claude call: worker flag, worktree, allowed dirs and the
    policy account's CLAUDE_CONFIG_DIR. Arguments default to the worker context set by
    set_worker_context; the worktree then falls back to the environment (the watcher exports
    it to the worker). With none of those, PR_REVISE_WORKTREE stays unset so the guard refuses
    (fail closed) rather than trusting the cwd."""
    env = dict(os.environ if base is None else base)
    ctx = _WORKER_CONTEXT
    repo = repo or ctx.get("repo")
    policy_path = policy_path or ctx.get("policy_path")
    env["PR_REVISE_WORKER"] = "1"
    boundary = worktree or ctx.get("worktree") or env.get("PR_REVISE_WORKTREE")
    if boundary:
        env["PR_REVISE_WORKTREE"] = boundary
    else:
        env.pop("PR_REVISE_WORKTREE", None)
    dirs = [d for d in (allowed_dirs if allowed_dirs is not None else ctx.get("allowed_dirs")) or [] if d]
    if dirs:
        env["PR_REVISE_ALLOWED_DIRS"] = ":".join(dirs)
    profile = account_config_dir(repo, policy_path) if repo else None
    if profile:
        env["CLAUDE_CONFIG_DIR"] = profile
    return env


def refuse_in_worker(tool):
    """Exit non-zero when running inside the headless worker (PR_REVISE_WORKER=1). Call at the
    entry of every writer, so a Bash-capable worker cannot drive the review or push flow."""
    if os.environ.get(IDENTITY.worker_env_flag) == "1":
        print(f"{tool}: refused: not allowed for the pr-revise worker "
              f"({IDENTITY.worker_env_flag}=1); the watcher publishes.", file=sys.stderr)
        sys.exit(1)


def as_dict():
    out = {}
    for k, v in globals().items():
        if not k.isupper() or k.startswith("_") or isinstance(v, WatcherIdentity):
            continue
        out[k] = v.strftime("%H:%M") if isinstance(v, time) else v
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    show = sub.add_parser("show")
    show.add_argument("key", nargs="?")
    args = ap.parse_args(argv)
    block = as_dict()
    if args.key:
        if args.key not in block:
            print(f"unknown key: {args.key}", file=sys.stderr)
            return 2
        print(json.dumps(block[args.key]))
    else:
        print(json.dumps(block, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
