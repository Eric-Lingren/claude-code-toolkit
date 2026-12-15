#!/usr/bin/env python3
"""Worktree of a PR head for one pr-revise run.

prepare(repo, number, rdir) fetches the PR head into the repo's local checkout (path from
repo-policy.json) and returns (path, error). Same-repo PR: the `wt` worktree of the head branch
when it sits at the PR head (a worktree that already existed is never moved; a new one is
fast-forwarded), so fix commits land on the branch. Otherwise a detached worktree under
<rdir>/wt. A detached worktree is kept after the run (its fix commits live there until the packet
is reviewed) and removed by remove() when the PR merges or closes.
Test hooks (env): PR_REVISE_WATCHER_GH swaps gh; PR_REVISE_WATCHER_WORKTREE_ENGINE swaps `wt`.
"""
import json
import os
import shutil
import subprocess

import config
import fixes

# Words the `wt` engine (~/.dotfiles/.scripts/worktree) dispatches as subcommands, not branch names.
WORKTREE_TIMEOUT_S = 300
WT_SUBCOMMANDS =frozenset({"ls", "stop", "rm", "help"})


def safe_branch(branch):
    """The branch, or None when `wt` would read it as a flag or subcommand (fail-safe: detached worktree)."""
    if not branch or branch.startswith("-") or branch in WT_SUBCOMMANDS:
        return None
    return branch


def checkout_path(repo):
    entry = config.policy_entry(repo) or {}
    path = entry.get("local_path")
    return os.path.expanduser(path) if path else None


def git(checkout, *args):
    """git in `checkout`; a timeout or spawn failure returns a failed result (rc 124), never raises."""
    try:
        return subprocess.run(["git", "-C", checkout, *args], capture_output=True, text=True,
                              timeout=fixes.GIT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", f"git {args[0]} timed out after {fixes.GIT_TIMEOUT}s")


def head_branch(repo, number):
    """Head branch of a same-repo PR, or None (fork PR, gh error, name `wt` would misread)."""
    try:
        proc = subprocess.run([config.gh_bin(), "pr", "view", str(number), "--repo", repo,
                               "--json", "headRefName,isCrossRepository"],
                              capture_output=True, text=True, timeout=config.GH_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return None
    try:
        data = json.loads(proc.stdout) if proc.returncode == 0 else {}
    except ValueError:
        return None
    return None if data.get("isCrossRepository") else safe_branch(data.get("headRefName"))


def branch_worktree(checkout, branch):
    path = None
    for line in git(checkout, "worktree", "list", "--porcelain").stdout.splitlines():
        if line.startswith("worktree "):
            path = line[len("worktree "):]
        elif line == f"branch refs/heads/{branch}":
            return path
    return None


def _branch_worktree_at(repo, number, checkout, sha):
    branch = head_branch(repo, number)
    if not branch or not os.path.exists(config.WORKTREE_ENGINE):
        return None
    existed = branch_worktree(checkout, branch)
    try:  # "n" answers "Create from base?": a branch not on origin is never invented from main
        made = subprocess.run([config.WORKTREE_ENGINE, branch, "--no-install", "--no-sync"],
                              cwd=checkout, input="n\n", capture_output=True, text=True, timeout=WORKTREE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = made.stdout.strip().splitlines()
    path = lines[-1] if made.returncode == 0 and lines else ""
    if not os.path.isdir(path):
        return None
    head = git(path, "rev-parse", "HEAD").stdout.strip()
    if head == sha:
        return path
    if existed:
        return None
    if (git(path, "merge-base", "--is-ancestor", head, sha).returncode == 0
            and git(path, "merge", "--ff-only", sha).returncode == 0):
        return path
    return None


def prepare(repo, number, rdir):
    checkout = checkout_path(repo)
    if not checkout or not os.path.isdir(checkout):
        return None, f"no local checkout for {repo}"
    fetched = git(checkout, "fetch", "origin", f"pull/{number}/head")
    if fetched.returncode != 0:
        return None, f"git fetch failed: {fetched.stderr.strip()[:300]}"
    sha = git(checkout, "rev-parse", "FETCH_HEAD")
    if sha.returncode != 0:
        return None, f"git rev-parse failed: {sha.stderr.strip()[:300]}"
    sha = sha.stdout.strip()
    path = _branch_worktree_at(repo, number, checkout, sha)
    if path:
        return path, None
    wt = os.path.join(rdir, "wt")
    added = git(checkout, "worktree", "add", "--detach", wt, sha)
    if added.returncode != 0:
        return None, f"git worktree add failed: {added.stderr.strip()[:300]}"
    return wt, None


def remove_failed_refs(repo, number):
    """Delete the saved failed fix attempts of a PR. Returns how many went."""
    checkout = checkout_path(repo)
    if not checkout or not os.path.isdir(checkout):
        return 0
    refs = git(checkout, "for-each-ref", "--format=%(refname)", f"{fixes.FAILED_REF_PREFIX}/{number}/").stdout.split()
    for ref in refs:
        git(checkout, "update-ref", "-d", ref)
    return len(refs)


def remove(repo, rdir):
    """Remove the detached worktree of a run dir (never a `wt` branch worktree). True if removed."""
    wt = os.path.join(rdir, "wt")
    if not os.path.isdir(wt):
        return False
    checkout = checkout_path(repo)
    if checkout and os.path.isdir(checkout):
        git(checkout, "worktree", "remove", "--force", wt)
    if os.path.isdir(wt):
        shutil.rmtree(wt, ignore_errors=True)
        if checkout and os.path.isdir(checkout):
            git(checkout, "worktree", "prune")
    return True
