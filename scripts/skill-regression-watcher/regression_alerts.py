#!/usr/bin/env python3
"""Alerts of the skill-regression watcher on the shared alert kit: the `n due` sidebar pill and one
banner per prompt with exactly three buttons (Run all, Skip, Skip today). A banner never starts a
run by itself: only a button press does (regression_banner.py).

Every call is best effort: a dead cmux socket or missing alerter never fails a tick.
Test hooks (env): SKILL_REGRESSION_WATCHER_CMUX, _NOTIFY, _ALERTER.
"""
import os

import config  # first: puts the shared core on sys.path
import alert_kit  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
BUTTONS = ("Run all", "Skip", "Skip today")

SPEC = alert_kit.AlertSpec(
    env_prefix=config.IDENTITY.env_prefix, workspace_title=config.WORKSPACE_TITLE,
    group="skill-regression-watcher", pill_key=config.PILL_KEY, pill_icon="checkmark.seal",
    pill_color="#F59E0B", ready_states=("prompt",),
    notify_default=os.path.normpath(os.path.join(HERE, "..", "notify", "notify.sh")),
    banner_actions=os.path.join(HERE, "regression_banner.py"))


def update_pill(count):
    """`n due` on the Regression Queue workspace; cleared at 0."""
    return alert_kit.set_pill_count(SPEC, count, "due")


def banner_message(skills):
    n = len(skills)
    return f"{n} skill regression suite{'' if n == 1 else 's'} due: {', '.join(skills)}"


def announce(skills):
    """Fire the banner (detached) and set the pill. Best effort."""
    if not skills:
        return update_pill(0)
    update_pill(len(skills))
    try:
        alert_kit.banner(SPEC, "Skill regression suites due", banner_message(skills),
                         alert_kit.find_workspace(SPEC), actionable=True)
    except Exception:  # noqa: BLE001
        pass
    return len(skills)
