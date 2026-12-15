#!/usr/bin/env python3
"""Alerts of the pr-revise watcher on the shared alert kit: the sidebar pill that shows runs
in progress, and banners for finished runs ("PR 21348: 4 fixes, 1 needs you, 2 dropped"; a click
opens a cmux workspace in the PR worktree running /pr-revise <PR>), collisions with the user's
edits, failures, timeouts, notify-only PRs and a refused start. No banner at run start.

Every call is best effort: a dead cmux socket or missing alerter never fails a tick. Banners
announce once per key (alert_kit dedup file in the state dir).
Test hooks (env): PR_REVISE_WATCHER_CMUX, PR_REVISE_WATCHER_NOTIFY, PR_REVISE_WATCHER_ALERTER.
"""
import dataclasses
import os
import shlex
import subprocess
import sys

import config  # first: puts the shared core on sys.path
import alert_kit  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
TITLE_MAX = 80
KINDS = ("failed", "notify-only", "probe", "done", "collision", "safety", "approved")

SPEC = alert_kit.AlertSpec(
    env_prefix=config.IDENTITY.env_prefix, workspace_title=config.WORKSPACE_TITLE,
    legacy_workspace_titles=config.LEGACY_WORKSPACE_TITLES, group="pr-revise-watcher", pill_key=config.PILL_KEY, pill_icon="gearshape",
    pill_color="#F59E0B", ready_states=("running",),
    notify_default=os.path.normpath(os.path.join(HERE, "..", "notify", "notify.sh")),
    banner_actions=os.path.join(HERE, "banner_actions.py"))
READY_SPEC = dataclasses.replace(SPEC, pill_key=config.READY_PILL_KEY, pill_icon="eye",
                                 pill_color="#8B5CF6", ready_states=("ready",))


def update_pill(running):
    """`n running` on the watcher's workspace; cleared at 0. Returns the count."""
    return alert_kit.set_pill_count(SPEC, running, "running")


def update_ready_pill(ready):
    """`n ready` beside the running pill, purple like the Review Queue's. Counts packets to
    review and approved PRs with nothing to change. Cleared at 0."""
    return alert_kit.set_pill_count(READY_SPEC, ready, "ready")


def banner_once(kind, key, title, message):
    """One banner per (kind, key), ever. Returns True when it fired."""
    state = alert_kit.load_dedup(config.STATE_DIR, KINDS)
    if key in state[kind]:
        return False
    try:
        alert_kit.banner(SPEC, title, message, alert_kit.find_workspace(SPEC), actionable=True)
    except Exception:  # noqa: BLE001 - an alert must never fail the tick
        return False
    state[kind].append(key)
    alert_kit.save_dedup(config.STATE_DIR, state)
    return True


def timeout(label, info):
    try:
        alert_kit.timeout_alert(SPEC, label, info["limit_minutes"],
                                alert_kit.find_workspace(SPEC), info.get("step"),
                                info.get("finished"))
    except Exception:  # noqa: BLE001
        pass


def summary_text(pr, piles, approved=False):
    """`PR 21348: 4 fixes, 1 needs you, 2 dropped` from the pile counts (fix, ask, ignore), or
    `PR 21348 approved: ...` once a reviewer has approved it."""
    fix, ask, ignore = (int((piles or {}).get(k) or 0) for k in ("fix", "ask", "ignore"))
    return (f"PR {pr}{' approved' if approved else ''}: {fix} {'fix' if fix == 1 else 'fixes'}, "
            f"{ask} {'needs' if ask == 1 else 'need'} you, {ignore} dropped")


def workspace_name(pr, repo=None, title=None):
    """`Revise dotfiles#136: Revise watcher smoke test`. Identifier first so sidebar truncation
    keeps it; title on one line and capped."""
    ident = f"Revise {repo.rsplit('/', 1)[-1]}#{pr}" if repo else f"Revise #{pr}"
    title = " ".join(str(title or "").split())
    if len(title) > TITLE_MAX:
        title = title[:TITLE_MAX - 1].rstrip() + "\u2026"
    return f"{ident}: {title}" if title else ident


def open_command(worktree, pr, repo=None, title=None):
    """Shell command a click or queue pick runs: a cmux workspace in the PR worktree running
    /pr-revise <PR>. Refuses (message on stderr, exit 1, nothing opened) when the worktree
    directory is gone, so a session never starts somewhere else. See session_command for why
    the session does its own `cd`."""
    guard = (f"[ -d {shlex.quote(worktree)} ] || "
             f"{{ echo {shlex.quote(missing_worktree_message(worktree))} >&2; exit 1; }}")
    cmd = f"{guard}; open -a cmux"
    binary = alert_kit.cmux_bin(SPEC)
    if binary:
        cmux = shlex.quote(binary)
        name = shlex.quote(workspace_name(pr, repo, title))
        # A failed create fails the open. Everything after it is best effort: a failed
        # rename or select never fails the open. No ref in the output means nothing to name.
        cmd += (f" && {{ out=$({cmux} new-workspace --cwd {shlex.quote(worktree)}"
                f" --command {shlex.quote(session_command(worktree, pr, repo))} ) || exit 1;"
                f" ws=$(printf '%s' \"$out\" | grep -oE 'workspace:[0-9]+' | head -1);"
                f" if [ -n \"$ws\" ]; then"
                f" {cmux} rename-workspace --workspace \"$ws\" {name} >/dev/null 2>&1 || true;"
                f" {cmux} rename-tab --workspace \"$ws\" {name} >/dev/null 2>&1 || true;"
                f" {cmux} select-workspace --workspace \"$ws\" >/dev/null 2>&1 || true;"
                f" fi; true; }}")
    return cmd


def missing_worktree_message(worktree):
    return f"pr-revise: worktree {worktree} is missing, so no session was started."


def session_command(worktree, pr, repo=None):
    """What the new workspace's shell runs: `cd <worktree> && env CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1 [CLAUDE_CONFIG_DIR=...] claude /pr-revise <PR>`.
    The `cd` is load-bearing. ~/.zshrc bounces any shell whose PWD is under `*/worktrees/*`
    back to the main clone (`_gx_bounce_to_main`) unless GX_WORKTREE_TARGET is set, and
    `cmux new-workspace` cannot pass env. So `--cwd` starts the shell in the PR worktree, the rc
    file moves it to main, and only then is this command typed in. The `cd` runs after the rc
    file, so it wins. Uses the real claude binary (the interactive shell `claude` is an alias
    that only echoes), under the repo policy account's CLAUDE_CONFIG_DIR when `repo` names one."""
    profile = config.account_config_dir(repo) if repo else None
    # CLAUDE_CODE_DISABLE_TERMINAL_TITLE keeps Claude from overwriting the name set on the
    # workspace and tab after launch.
    env = "env CLAUDE_CODE_DISABLE_TERMINAL_TITLE=1 "
    if profile:
        env += f"CLAUDE_CONFIG_DIR={shlex.quote(profile)} "
    return (f"cd {shlex.quote(worktree)} && "
            f"{env}{shlex.quote(config.claude_bin())} {shlex.quote(f'/pr-revise {pr}')}")


def request_selection(pr, repo=None):
    """What a click queues for the Revise Queue pane: `Org/Repo#PR`, or the bare PR number."""
    return f"{repo}#{pr}" if repo else str(pr)


def _send(title, message, click, pr=None, repo=None):
    """Banner whose click runs `click` (a shell command). With a pr, the click instead queues
    an open request for the pane (banner_actions), since a click runs outside cmux."""
    if alert_kit.alerter_bin(SPEC):
        args = [sys.executable, SPEC.banner_actions, "--title", title, "--message", message,
                "--command", click]
        if pr:
            args += ["--pr", str(pr)]
            if repo:
                args += ["--repo", repo]
        try:
            subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return
        except OSError:
            pass
    subprocess.run([alert_kit.notify_bin(SPEC), "--title", title, "--message", message,
                    "--group", SPEC.group, "--execute", click],
                   capture_output=True, text=True, timeout=SPEC.notify_timeout)


def notify_once(kind, key, title, message, worktree=None, pr=None, repo=None, pr_title=None):
    """banner_once whose click opens the PR worktree in cmux (when worktree and pr are known)."""
    if not (worktree and pr):
        return banner_once(kind, key, title, message)
    state = alert_kit.load_dedup(config.STATE_DIR, KINDS)
    if key in state[kind]:
        return False
    try:
        _send(title, message, open_command(worktree, pr, repo, pr_title), pr=pr, repo=repo)
    except Exception:  # noqa: BLE001 - an alert must never fail the tick
        return False
    state[kind].append(key)
    alert_kit.save_dedup(config.STATE_DIR, state)
    return True
