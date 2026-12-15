#!/usr/bin/env python3
"""Alerts for the PR review watcher: sidebar pill, banners, reminder, failure notice.

The event log stays the source of truth. Everything here is derived from the
reduced queue, so a dismissed banner loses nothing. The only extra state is
STATE_DIR/alerts.json, a dedup list of request ids already announced as ready or
failed, so a banner fires once per readiness, not once per tick.

run(now)  (called at the end of each watcher tick)
  - pill: `cmux set-status reviews "<n> ready"` on the Review Queue workspace, where n
    counts requests in ready or reminded state; cleared when n is 0.
  - banner (group "reviews", replaces the previous one): "PR #N review ready:
    <title>" for one request, "<k> reviews ready" for several in one tick. Ready
    and reminder banners use alerter when installed: banner_actions.py runs
    detached and shows a persistent banner with Options actions (Open review,
    Later); a click on it also opens the review (see that file). Without
    alerter, and for failure banners, it is a plain notify.sh banner.
  - reminder: a request ready for REMINDER_AFTER_OFFICE_MINUTES office minutes gets
    one banner and a `reminded` event (state reminded), then never again.
  - failure: "Review failed: PR #N (<reason>)" once per failed request.
Clicking a plain banner activates cmux and selects the Review Queue workspace when it exists.

Every cmux call runs under a short timeout and never raises: a dead socket must
not fail the tick. cmux notify is deliberately not used.

The cmux, banner and dedup machinery is the shared core's (watcher-core/alert_kit.py);
this file is the review watcher's policy on top: what to announce and when.

CLI:  alerts.py pill     update the pill only (for the queue view)
      alerts.py run      run the full alerts step now

Test hooks (env): REVIEW_WATCHER_CMUX, REVIEW_WATCHER_NOTIFY, REVIEW_WATCHER_ALERTER
replace the binaries (REVIEW_WATCHER_ALERTER="" means no alerter).
"""
import argparse
import os
import sys

import config  # first: puts the shared core on sys.path
import alert_kit  # noqa: E402
import events  # noqa: E402
from office_minutes import office_minutes  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WORKSPACE_TITLE = "🦉 Review Queue"
# Earlier titles. workspace.ensure() renames a workspace still carrying one.
LEGACY_WORKSPACE_TITLES = ("Review Watcher", "Reviews")
NOTIFY_DEFAULT = os.path.normpath(os.path.join(HERE, "..", "notify", "notify.sh"))
BANNER_ACTIONS = os.path.join(HERE, "banner_actions.py")
CMUX_TIMEOUT_SECONDS = 3
NOTIFY_TIMEOUT_SECONDS = 10
GROUP = "reviews"
PILL_KEY = "reviews"
PILL_ICON = "eye"
PILL_COLOR = "#8B5CF6"  # owl purple
READY_STATES = ("ready", "reminded")


def spec():
    """The review watcher as the shared alert kit sees it (module values read per call)."""
    return alert_kit.AlertSpec(
        env_prefix=config.IDENTITY.env_prefix, workspace_title=WORKSPACE_TITLE,
        legacy_workspace_titles=LEGACY_WORKSPACE_TITLES, group=GROUP, pill_key=PILL_KEY,
        pill_icon=PILL_ICON, pill_color=PILL_COLOR, ready_states=READY_STATES,
        notify_default=NOTIFY_DEFAULT, banner_actions=BANNER_ACTIONS,
        cmux_timeout=CMUX_TIMEOUT_SECONDS, notify_timeout=NOTIFY_TIMEOUT_SECONDS,
    )


def alerts_path():
    return alert_kit.dedup_path(config.STATE_DIR)


def cmux_bin():
    return alert_kit.cmux_bin(spec())


def alerter_bin():
    return alert_kit.alerter_bin(spec())


def notify_bin():
    return alert_kit.notify_bin(spec())


def cmux(*args):
    """Run a cmux command. Returns stdout, or None on any failure or timeout."""
    return alert_kit.cmux(spec(), *args)


workspace_titled = alert_kit.workspace_titled


def reviews_workspace():
    """The watcher workspace, matched by its current title or a legacy one."""
    return alert_kit.find_workspace(spec())


def update_pill(entries, workspace=None):
    return alert_kit.update_pill(spec(), entries, workspace)


def click_command(workspace):
    return alert_kit.click_command(spec(), workspace)


def banner(title, message, workspace, actionable=False, pr=None):
    """actionable: alerter banner with Options actions; open targets pr (None = oldest ready)."""
    alert_kit.banner(spec(), title, message, workspace, actionable, pr)


# --- dedup state -------------------------------------------------------------


def load_alerted():
    return alert_kit.load_dedup(config.STATE_DIR)


def save_alerted(state):
    alert_kit.save_dedup(config.STATE_DIR, state)


# --- the alerts step ---------------------------------------------------------


def _label(e):
    return f"PR #{e['pr']}"


def run(now=None):
    now = now or events.parse_ts(events.now_iso())
    entries = events.reduce_events(events.read(), now)
    alerted = load_alerted()
    ws = reviews_workspace()

    new_ready = [e for e in entries
                 if e["state"] in READY_STATES and e["request_id"] not in alerted["ready"]]
    if len(new_ready) == 1:
        e = new_ready[0]
        banner("Review ready: run review-open", f"{_label(e)} {'re-review' if e.get('rereview') else 'review'} ready: {e.get('title') or e['repo']}", ws,
               actionable=True, pr=e["pr"])
    elif new_ready:
        banner("Reviews ready: run review-open", f"{len(new_ready)} reviews ready", ws,
               actionable=True)
    alerted["ready"] += [e["request_id"] for e in new_ready]

    # Reminder: once per request, only for ones that were not just announced.
    just = {e["request_id"] for e in new_ready}
    for e in entries:
        if e["state"] != "ready" or e["request_id"] in just or not e.get("ready_at"):
            continue
        waited = office_minutes(events.parse_ts(e["ready_at"]), now)
        if waited < config.REMINDER_AFTER_OFFICE_MINUTES:
            continue
        events.append("reminded", e["repo"], e["pr"], e["request_id"])
        banner("Review reminder: run review-open",
               f"{_label(e)} review still waiting ({waited} office min): "
               f"{e.get('title') or e['repo']}", ws, actionable=True, pr=e["pr"])
        e["state"] = "reminded"

    for e in entries:
        if e["state"] == "failed" and e["request_id"] not in alerted["failed"]:
            if e.get("timed_out"):
                # Its own loud alert, on the first timeout (no "retry later" wait).
                alert_kit.timeout_alert(
                    spec(), _label(e), e.get("timeout_limit_minutes", config.REVIEW_TIMEOUT_MINUTES),
                    ws, step=e.get("timeout_step"), finished=e.get("timeout_finished"))
                alerted["failed"].append(e["request_id"])
                continue
            banner("Review failed",
                   f"Review failed: {_label(e)} ({e.get('failed_reason') or 'unknown'})", ws)
            alerted["failed"].append(e["request_id"])

    update_pill(entries, ws)
    save_alerted(alerted)


def main(argv=None):
    p = argparse.ArgumentParser(description="Review watcher alerts")
    p.add_argument("cmd", choices=("pill", "run"))
    args = p.parse_args(argv)
    if args.cmd == "pill":
        update_pill(events.reduce_events(events.read()))
    else:
        run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
