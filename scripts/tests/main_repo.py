"""Throwaway git repo with a main branch, for tests that run the real log-learning.py.

log-learning.py refuses to write when it cannot read HEAD, the commit shared with main or the
tree status from LOG_LEARNING_DOTFILES_DIR, and CI has no ~/.dotfiles checkout.
"""

import subprocess


def git(repo, *args):
    """Run git in repo with a throwaway identity; return its stripped stdout."""
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
         "-c", "commit.gpgsign=false", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def init_main_repo(repo):
    """Make repo a git repo on main with one empty commit; files already there stay untracked."""
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q")
    git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    git(repo, "commit", "-q", "--allow-empty", "--no-verify", "-m", "init")
    return repo
