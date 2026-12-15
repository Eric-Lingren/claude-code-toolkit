#!/usr/bin/env python3
"""learnings-push.py — commit and push the learnings lane's files straight to GitHub's main, safely.

What: after the post-merge write-back or an interactive run has changed any of the four lane files in claude-code-shared/learnings/
  (unified-learnings.jsonl, lane-events.jsonl, lane-target-attempts.json, lesson-groups-filed.json;
  the list is config.PUSH_ALLOWLIST), this commits the changed ones in one commit and pushes it to
  origin/main. Files with no change are not staged. It deliberately skips the PR gate, the same
  way change records do (see attribution/change_records_push.py, whose shape this copies).
  This replaces the Phase 2 rule that allowed the learnings file alone.
Refusal: it never commits or pushes anything outside the allowlist. Any other STAGED file makes it
  refuse before committing (exit 2). Any unpushed commit on local main that touches a file outside
  the allowlist also makes it refuse (exit 2), so someone's half-finished work is never pushed. A
  not-on-main checkout is a refusal too, and so is a checkout with a merge, rebase, cherry-pick, revert or
  bisect in progress (the user's own git operation must not be raced). Unstaged edits to other files are left alone: the commit
  is a pathspec (--only) commit.
Retry: a rejected push triggers `git fetch`, `git rebase origin/main`, then another push, up to
  MAX_PUSH_ATTEMPTS pushes in total. It never autostashes: if tracked files are dirty and a
  rebase is needed, it fails with a message instead. The repo's .gitattributes marks the learnings
  file merge=union so concurrent end-of-file appends rebase cleanly. A conflict that still happens
  is aborted, leaving local main as it was; the commit stays unpushed and, because the same
  conflict recurs, later runs fail the same way until a human resolves it.
Nothing to do: with no change to any allowlisted file and nothing unpushed it exits 0 and makes no
  commit (idle ticks create no commits).
Exit codes: 0 pushed or nothing to push; 1 failed (fetch, rebase or push problem); 2 refused.
When: run by .githooks/post-merge on main after a pull (after the write-back and the metrics line); also usable by hand.

Importable: push_learnings.
Usage: learnings-push.py [--repo PATH]
"""
import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LANE = HERE.parent / "learnings-lane"  # config.py and lane_loader.py stay with the lane
sys.path.insert(0, str(LANE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(LANE))
config = load_module("lane_config", LANE / "config.py")
MAX_PUSH_ATTEMPTS = config.MAX_PUSH_ATTEMPTS
SHORT_SHA_LEN = config.SHORT_SHA_LEN
MAX_LISTED = config.MAX_LISTED
BACKLOG_WARN = config.PUSH_BACKLOG_WARN
NET_TIMEOUT = config.PUSH_NET_TIMEOUT_SECONDS

REMOTE = "origin"
BRANCH = "main"
REMOTE_REF = f"refs/remotes/{REMOTE}/{BRANCH}"
ALLOWED_RELS = tuple(config.PUSH_ALLOWLIST)
LEARNINGS_REL = ALLOWED_RELS[0]
COMMIT_SUBJECT = "Update learnings lane files"

EXIT_OK, EXIT_FAILED, EXIT_REFUSED = 0, 1, 2

# Entries in the git dir that mean the user is mid-operation. Committing, rebasing or pushing now would
# race it or fold into it.
IN_PROGRESS_MARKERS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD", "rebase-merge",
                       "rebase-apply", "BISECT_LOG", "sequencer", "index.lock")


def _git(repo, *args, timeout=60):
    return config.git_run(repo, *args, timeout=timeout)


_oneline = config.oneline


def _result(status, message, backlog=None):
    """backlog: unpushed local commits left after this pass; None when it could not be counted."""
    return {"status": status, "message": message, "backlog": backlog}


def backlog_warning(backlog, threshold=None):
    """A warning line when the unpushed backlog is at or above the threshold, else None."""
    threshold = BACKLOG_WARN if threshold is None else threshold
    if backlog is None or backlog < threshold:
        return None
    return (f"learnings push backlog: {backlog} unpushed commit(s) on local {BRANCH} "
            f"(warn at {threshold}); pushes are failing, check the push messages")


def _current_branch(repo):
    return _git(repo, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()


def _operation_in_progress(repo):
    """Name of the git operation underway in the checkout (e.g. 'MERGE_HEAD'), else None."""
    proc = _git(repo, "rev-parse", "--absolute-git-dir")
    if proc.returncode != 0:
        return None
    gitdir = Path(proc.stdout.strip())
    for name in IN_PROGRESS_MARKERS:
        if (gitdir / name).exists():
            return name
    return None


def _lines(proc):
    return [ln for ln in proc.stdout.split("\n") if ln]


def _fetch(repo):
    return _git(repo, "fetch", "-q", REMOTE, f"+refs/heads/{BRANCH}:{REMOTE_REF}",
                timeout=NET_TIMEOUT)


COMMIT_MARK = "\x01"


def _scan_unpushed(repo, allowed):
    """One `git log` over the unpushed range. Returns (shas, others, error_proc).

    shas: every unpushed commit, newest first. others: those that are not a non-merge commit
    touching only allowlisted files. error_proc: the failed git process, else None.
    """
    # --no-renames: log honours diff.renames, which would hide the old path of a rename.
    log = _git(repo, "log", f"--format={COMMIT_MARK}%H %P", "--name-only", "--no-renames",
               f"{REMOTE_REF}..{BRANCH}")
    if log.returncode != 0:
        return [], [], log
    shas, others = [], []
    for chunk in log.stdout.split(COMMIT_MARK)[1:]:
        header, *files = [ln for ln in chunk.split("\n") if ln]
        sha, *parents = header.split()
        shas.append(sha)
        # merge commits (2+ parents) and root commits (0) are not learnings commits; an empty
        # commit (no files) is not either
        if len(parents) != 1 or not files or not all(f in allowed for f in files):
            others.append(sha)
    return shas, others, None


def _rebase_onto_remote(repo):
    """Fetch and replay local commits onto GitHub's main. Returns None on success, else a result."""
    fetch = _fetch(repo)
    if fetch.returncode != 0:
        return _result("failed", f"warning: push failed: fetch: {_oneline(fetch)}")
    status = _git(repo, "status", "--porcelain", "--untracked-files=no")
    busy = _operation_in_progress(repo)  # re-check: the user may have started an operation since the start-of-run check
    if busy:
        return _result("refused", f"refused: a git operation is in progress ({busy}); no rebase, "
                                  f"the next run will push")
    if status.returncode != 0:  # a failed or timed-out status must not read as a clean tree
        return _result("failed", f"warning: push failed: git status failed: {_oneline(status)}")
    dirty = status.stdout.strip()
    if dirty:
        return _result("failed", (f"warning: push failed: GitHub's {BRANCH} has moved and the "
                                  f"tree has uncommitted changes; commit or stash them, the "
                                  f"next run will push"))
    rebase = _git(repo, "rebase", REMOTE_REF, timeout=NET_TIMEOUT)
    if rebase.returncode != 0:
        _git(repo, "rebase", "--abort")
        return _result("failed", f"warning: push failed: rebase onto {REMOTE}/{BRANCH}: "
                                 f"{_oneline(rebase)}")
    return None


def _commit_message(changed):
    shown = [Path(f).name for f in changed[:MAX_LISTED]]
    if len(changed) > MAX_LISTED:
        shown.append(f"+{len(changed) - MAX_LISTED} more")
    return COMMIT_SUBJECT + "\n\n" + "\n".join(f"- {name}" for name in shown)


def push_learnings(repo, allowed=ALLOWED_RELS):
    """Commit the changed allowlisted files (one commit), then push, retrying a rejected push.

    Returns {"status": "pushed"|"nothing"|"refused"|"failed", "message": str, "backlog": int|None};
    backlog is the count of unpushed commits left after this pass (None when it was not counted).
    """
    repo = Path(repo).resolve()
    try:
        return _push(repo, tuple(allowed))
    except Exception as exc:  # an unattended job must never die with a traceback
        return _result("failed", f"warning: push failed: {exc}")


def _push(repo, allowed):
    branch = _current_branch(repo)
    if branch != BRANCH:
        return _result("refused", f"refused: on '{branch or 'detached HEAD'}', not {BRANCH}")
    busy = _operation_in_progress(repo)
    if busy:
        return _result("refused", f"refused: a git operation is in progress ({busy}); nothing committed, "
                                  f"the next run will push")
    if _git(repo, "remote", "get-url", REMOTE).returncode != 0:
        return _result("failed", f"warning: push failed: no '{REMOTE}' remote")

    staged = _lines(_git(repo, "diff", "--cached", "--name-only"))
    foreign = [f for f in staged if f not in allowed]
    if foreign:
        shown = ", ".join(foreign[:MAX_LISTED])
        return _result("refused", f"refused: staged changes outside the lane allowlist ({shown}); "
                                  f"nothing committed")

    fetch = _fetch(repo)
    if fetch.returncode != 0:
        return _result("failed", f"warning: push failed: fetch: {_oneline(fetch)}")

    unpushed, others, scan_error = _scan_unpushed(repo, allowed)
    if scan_error:
        return _result("failed", f"warning: push failed: log: {_oneline(scan_error)}")
    if others:
        shown = ", ".join(sha[:SHORT_SHA_LEN] for sha in others[:MAX_LISTED])
        return _result("refused", f"refused: local {BRANCH} has {len(others)} unpushed "
                                  f"commit(s) that touch files outside the lane allowlist ({shown}); "
                                  f"push them by hand", backlog=len(unpushed))

    status = _git(repo, "status", "--porcelain", "--untracked-files=all", "--", *allowed)
    changed = [ln[3:] for ln in _lines(status)]
    if changed:
        busy = _operation_in_progress(repo)  # re-check right before touching the index
        if busy:
            return _result("refused", f"refused: a git operation is in progress ({busy}); nothing committed, "
                                      f"the next run will push", backlog=len(unpushed))
        add = _git(repo, "add", "--", *changed)
        if add.returncode != 0:
            return _result("failed", f"warning: git add failed: {_oneline(add)}")
        busy = _operation_in_progress(repo)  # re-check right before the commit
        if busy:
            _git(repo, "reset", "-q", "--", *changed)
            return _result("refused", f"refused: a git operation is in progress ({busy}); nothing committed, "
                                      f"the next run will push", backlog=len(unpushed))
        # Trailing path makes this an --only commit. --no-verify: a pre-commit hook that
        # git-adds other files must not pull them into this commit.
        commit = _git(repo, "commit", "-q", "--no-verify", "-m", _commit_message(changed), "--", *changed)
        if commit.returncode != 0:
            _git(repo, "reset", "-q", "--", *changed)
            return _result("failed", f"warning: git commit failed: {_oneline(commit)}",
                           backlog=len(unpushed))
        unpushed = _git(repo, "rev-list", f"{REMOTE_REF}..{BRANCH}").stdout.split()

    if not unpushed:
        return _result("nothing", "nothing to push", backlog=0)

    last = ""
    for attempt in range(1, MAX_PUSH_ATTEMPTS + 1):
        push = _git(repo, "push", "-q", REMOTE, f"refs/heads/{BRANCH}:refs/heads/{BRANCH}",
                    timeout=NET_TIMEOUT)
        if push.returncode == 0:
            n = len(unpushed)
            return _result("pushed", f"pushed {n} learnings commit{'' if n == 1 else 's'} to "
                                     f"{REMOTE}/{BRANCH}", backlog=0)
        last = _oneline(push)
        if attempt == MAX_PUSH_ATTEMPTS:
            break
        problem = _rebase_onto_remote(repo)
        if problem:
            return dict(problem, backlog=len(unpushed))
    return _result("failed", f"warning: push failed after {MAX_PUSH_ATTEMPTS} attempts: {last}",
                   backlog=len(unpushed))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Commit and push the learnings lane files to main.")
    parser.add_argument("--repo", default=None, help="repo root (default: git toplevel of cwd)")
    args = parser.parse_args(argv)
    repo = args.repo
    if repo is None:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, check=False)
        if top.returncode != 0:
            print("learnings_push: not inside a git repo", file=sys.stderr)
            return EXIT_FAILED
        repo = top.stdout.strip()
    result = push_learnings(repo)
    print(result["message"])
    warning = backlog_warning(result.get("backlog"))
    if warning:
        print(f"warning: {warning}")
    return {"pushed": EXIT_OK, "nothing": EXIT_OK, "refused": EXIT_REFUSED}.get(
        result["status"], EXIT_FAILED)


if __name__ == "__main__":
    sys.exit(main())
