#!/usr/bin/env python3
"""One tick of the pr-revise watcher (launchd runs it every CHECK_INTERVAL_MINUTES, 2 minutes).

Independent of the review watcher: own detection (poll.py), launchd job and label, cmux
workspace and pill, state folder, active hours and 30-minute run limit. It runs only the
background steps (pipeline.py run), stops at a validated packet, and has no permission to push
or post: the worker's headless claude calls run under the worker guard (PR_REVISE_WORKER=1).

A tick, in order:
  0. Supervise on EVERY tick, all day: a finished worker (its run.json holds a status) closes
     its run as done or failed; a run past the limit is killed (process group) and fails with a
     timeout; a worker that died without a result fails.
  1. Active-hours gate: outside weekdays 08:50-18:00 America/Los_Angeles, unless a manual
     after-hours window is open (--open-window), stop here (no polling, no new work).
  1a. Mute gate: no runs view process alive (view_restart.view_open) also stops here.
     Closing the Revise Queue pane mutes this machine until a view starts again (next
     cmux launch, or the revise-queue alias).
  1b. Due check (due_reason): the tick exits here, with no gh call, unless work is due: a regular
     poll (every POLL_INTERVAL_MINUTES, 5), a pending PR whose quiet window has ended (ready_at),
     a run that just finished (the tick_kick tick), queued rounds, or a live run. The GitHub poll
     itself runs only for the first three; a live run or queued round alone just starts/refreshes.
  2. Poll (poll.py): per-PR decisions start | wait | ready | none.
  3. Merge or close: a tracked PR missing from the open list loses its queued work, a live run
     is killed, and its unreviewed packets are marked dead (packet_status.mark_dead).
  4. Queue: a `start` decision adds its comment ids to the PR's next round. A repo without a
     repo-policy.json entry or without a local checkout is notify-only (one banner, no run).
     One run per PR at a time: ids that arrive while a run is live wait (run_waiting event)
     and start the next round after it ends. The quiet rule is poll.py's: it only says
     `start` once the quiet period passed. Fix-first is on for every eligible repo.
  5. Start queued rounds, unless the hook probe has not passed (event + one banner instead).
     The worker is `pipeline.py run` launched detached with PR_REVISE_WORKER=1, the PR
     worktree, the allowed dirs and the CLAUDE_CONFIG_DIR of the repo-policy account.
  6. Workspace and pill (runs in progress).

Usage: watcher.sh [--once] [--dry-run] [--open-window]
  --open-window  open the manual after-hours window (MANUAL_RUN_MINUTES) and exit
Test hooks (env): PR_REVISE_WATCHER_NOW (epoch or ISO), PR_REVISE_WATCHER_HOME,
PR_REVISE_WATCHER_POLICY, PR_REVISE_WATCHER_TIMEOUT_SECONDS, PR_REVISE_WATCHER_PIPELINE
(worker script), PR_REVISE_WATCHER_GH, _CMUX, _NOTIFY, _ALERTER, _WORKTREE_ENGINE.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import config  # first: puts the shared core on sys.path
import active_hours  # noqa: E402
import alerts  # noqa: E402
import event_log  # noqa: E402
import packet_status  # noqa: E402
import poll as poll_mod  # noqa: E402
import probe  # noqa: E402
import ready_queue  # noqa: E402
import revise_events as ev  # noqa: E402
import run_supervision  # noqa: E402
import run_worktree  # noqa: E402
import safety_monitor  # noqa: E402
import view_restart  # noqa: E402
import worker_launch  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))


def pipeline_script():
    """The worker script (pipeline.py run ...); the env hook swaps it for a stub in tests."""
    return os.environ.get("PR_REVISE_WATCHER_PIPELINE") or os.path.join(HERE, "pipeline.py")


def log(msg):
    print(msg, flush=True)


# --- clock, hours -------------------------------------------------------------


def now():
    return datetime.fromtimestamp(poll_mod.now_epoch(), timezone.utc)


def schedule():
    return active_hours.Schedule(
        tz=ZoneInfo(config.TIMEZONE), weekdays=config.WEEKDAYS,
        office_start=config.OFFICE_HOURS_START, office_end=config.OFFICE_HOURS_END,
        active_start=config.ACTIVE_WINDOW_START, active_end=config.ACTIVE_WINDOW_END,
        active_weekdays=config.ACTIVE_WEEKDAYS)


def in_hours(at):
    return schedule().in_active_window(at) or active_hours.manual_is_open(config.STATE_DIR, at)


def view_open():
    return view_restart.view_open(config.VIEW_PID_FILE)


def open_manual_window():
    return active_hours.manual_extend(config.STATE_DIR, now(), config.MANUAL_RUN_MINUTES)


def timeout_seconds():
    return run_supervision.timeout_seconds(
        config.IDENTITY.env("TIMEOUT_SECONDS"), config.RUN_TIMEOUT_MINUTES)


# --- due check ---------------------------------------------------------------------
# A tick comes every CHECK_INTERVAL_MINUTES but the GitHub poll stays on POLL_INTERVAL_MINUTES.
# The regular poll may fire up to POLL_SLACK_SECONDS early so tick jitter never skips a slot.

POLL_SLACK_SECONDS = 60
POLL_REASONS = ("finished", "poll", "ready_at")


def ready_at_passed(at_epoch):
    """True when a pending PR's quiet window has ended (poll-state: clock + QUIET_SECONDS)."""
    try:
        entries = poll_mod.load_state().values()
    except (OSError, ValueError):
        return False
    for e in entries:
        if isinstance(e, dict) and e.get("pending") and e.get("clock") is not None \
                and at_epoch >= e["clock"] + poll_mod.QUIET_SECONDS:
            return True
    return False


def due_reason(state, at_epoch, finished):
    """Why this tick has work, or None (idle: no network, nothing to do). Local reads only."""
    last = state.get("last_poll_at")
    if last is None or not 0 <= at_epoch - last < config.POLL_INTERVAL_MINUTES * 60 - POLL_SLACK_SECONDS:
        return "poll"
    if finished:
        return "finished"
    if ready_at_passed(at_epoch):
        return "ready_at"
    for r in state["prs"].values():
        if r.get("next_ids") and r.get("state") != "running":
            return "queued"
        if r.get("state") == "running":
            return "running"
    return None


# --- per-PR state ---------------------------------------------------------------
# {"prs": {"Org/Repo#N": {repo, pr, request_id, state: running|done|failed|cancelled,
#                          next_ids: [comment ids queued for the next round]}}}


def load_state():
    try:
        with open(config.STATE_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    data.setdefault("prs", {})
    return data


def save_state(state):
    os.makedirs(os.path.dirname(config.STATE_PATH), exist_ok=True)
    tmp = config.STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
    os.replace(tmp, config.STATE_PATH)


def pr_key(repo, number):
    return f"{repo}#{number}"


def split_key(key):
    repo, _, number = key.rpartition("#")
    return repo, int(number)


def run_entries(state):
    """Live runs as the shared supervision core wants them."""
    return [{"repo": r["repo"], "pr": r["pr"], "request_id": r["request_id"], "state": "running"}
            for r in state["prs"].values() if r.get("state") == "running"]


def record_for(state, request_id):
    for r in state["prs"].values():
        if r.get("request_id") == request_id:
            return r
    return None


def run_dir(request_id):
    return run_supervision.run_dir(config.RUNS_DIR, request_id)


def result_path(request_id):
    """run.json that pipeline.py writes when it finishes (the supervision run.json, with the
    pid, sits one level up)."""
    return os.path.join(run_dir(request_id), "out", "run.json")


def emit(etype, rec, data=None):
    try:
        ev.emit(etype, rec["repo"], rec["pr"], rec["request_id"], data=data)
    except (OSError, ValueError):
        pass


# --- supervision ---------------------------------------------------------------


def stamp(rec):
    """When rec entered its current state (ISO, UTC); the Revise Queue pane shows the wait."""
    rec["since"] = now().isoformat()


def finish_run(rec, status, data=None):
    rec["state"] = status
    stamp(rec)
    emit(ev.RUN_DONE if status == "done" else ev.RUN_FAILED, rec, data)


def reconcile_finished(state, dry_run, changes):
    """A dead worker with a pipeline result closes its run: done at a validated packet, else
    failed. A dead worker without one is left to supervise() (died silently)."""
    for e in run_entries(state):
        rec = record_for(state, e["request_id"])
        run = run_supervision.read_run(config.RUNS_DIR, e["request_id"])
        if not run or run_supervision.pid_alive(run["pid"]):
            continue
        try:
            with open(result_path(e["request_id"]), encoding="utf-8") as fh:
                result = json.load(fh)
        except (OSError, ValueError):
            continue
        status = "done" if result.get("status") == "done" else "failed"
        if dry_run:
            log(f"would mark {status} {rec['repo']}#{rec['pr']}")
            continue
        errors = result.get("errors") or []
        finish_run(rec, status, {"errors": errors[:3]} if errors else None)
        log(f"{status} {rec['repo']}#{rec['pr']} {e['request_id']}")
        changes.append({"kind": status, "repo": rec["repo"], "pr": rec["pr"],
                        "request_id": e["request_id"]})
        collision_alert(rec, result)
        if status == "done":
            rec["attempt"] = 0
            if any((result.get("piles") or {}).values()):  # no comments: nothing to tell you
                alerts.notify_once("done", e["request_id"], "PR revise finished",
                                   alerts.summary_text(rec["pr"], result.get("piles"), rec.get("approved")),
                                   worktree=rec.get("worktree"), pr=rec["pr"], repo=rec.get("repo"),
                                   pr_title=rec.get("title"))
        else:
            handle_failure(rec, "; ".join(errors[:1]) or "run failed")


def collision_alert(rec, result):
    """The worker found the user's edits mid-run (fixes.py logged edits_appeared_mid_run under
    the pipeline run id): one alert saying what it stopped doing."""
    run_id = result.get("run_id")
    if not run_id:
        return
    try:
        events = [e for e in ev.log().read()
                  if e["type"] == ev.EDITS_APPEARED_MID_RUN and e.get("request_id") == run_id]
    except (OSError, ValueError):
        return
    if not events:
        return
    moved = len(events[-1].get("data", {}).get("moved_to_ask") or [])
    alerts.notify_once(
        "collision", run_id, "PR revise found your edits",
        f"PR {rec['pr']}: your uncommitted edits appeared mid-run. Stopped committing fixes; "
        f"{moved} fix(es) moved to Ask.", worktree=rec.get("worktree"), pr=rec["pr"],
        repo=rec.get("repo"), pr_title=rec.get("title"))


def handle_failure(rec, reason, timed_out=False):
    """A whole-run failure retries once on the next tick with the same comments, then raises one
    failure alert with the reason. A timeout already alerted through the shared core, so it
    only retries."""
    if not rec.get("attempt") and rec.get("last_ids"):
        rec["next_ids"] = sorted(set(rec.get("next_ids") or []) | set(rec["last_ids"]))
        rec["retrying"] = True
        rec["retry_hold"] = True  # not this tick: the retry starts on the next one
        log(f"retry queued {rec['repo']}#{rec['pr']} ({reason})")
        return
    rec["attempt"] = 0
    if not timed_out:
        alerts.banner_once("failed", rec["request_id"], "PR revise run failed",
                           f"{rec['repo']}#{rec['pr']}: {reason}")


def supervise(state, dry_run, changes):
    def fail(entry, reason):
        rec = record_for(state, entry["request_id"])
        finish_run(rec, "failed", {"reason": reason})
        handle_failure(rec, reason)

    def on_timeout(entry, info):
        rec = record_for(state, entry["request_id"])
        finish_run(rec, "failed", event_log.timeout_data(info))
        alerts.timeout(f"{entry['repo']}#{entry['pr']}", info)
        handle_failure(rec, "timeout", timed_out=True)

    reconcile_finished(state, dry_run, changes)
    return run_supervision.supervise_tick(
        lambda: run_entries(state), dry_run, changes, config.RUNS_DIR, timeout_seconds(),
        fail, log, on_timeout=on_timeout)


# --- merge / close ---------------------------------------------------------------


def cancel_closed(state, open_keys, dry_run):
    """Everything tied to a PR that is no longer open: kill its live run, drop queued work,
    mark unreviewed packets dead. open_keys is the poll's list of open PRs."""
    for key, rec in sorted(state["prs"].items()):
        if key in open_keys:
            continue
        live = rec.get("state") == "running"
        if not (live or rec.get("next_ids")):
            continue
        if dry_run:
            log(f"would cancel {key}")
            continue
        if live:
            run = run_supervision.read_run(config.RUNS_DIR, rec["request_id"])
            if run:
                run_supervision.kill_group(run["pid"], run.get("start_time"))
            rec["state"] = "cancelled"
        rec["next_ids"] = []
        emit(ev.RUN_CANCELLED, rec)
        run_worktree.remove(rec["repo"], run_dir(rec["request_id"]))
        run_worktree.remove_failed_refs(rec["repo"], rec["pr"])
        log(f"cancelled {key}")
    for entry in packet_status.unreviewed():
        key = pr_key(entry["repo"], entry["pr"])
        if key in open_keys:
            continue
        if dry_run:
            log(f"would mark packet dead {key}")
            continue
        if packet_status.mark_dead(entry["repo"], entry["pr"]):
            run_worktree.remove_failed_refs(entry["repo"], entry["pr"])
            try:
                ev.emit(ev.PACKET_DEAD, entry["repo"], entry["pr"], f"packet-{key}",
                        data={"round": entry.get("round")})
            except (OSError, ValueError):
                pass
            log(f"packet dead {key}")


# --- queue and launch --------------------------------------------------------------


def policy_mode(repo, exists=None):
    return ready_queue.eligible(repo, config.REPO_POLICY_PATH, exists or os.path.isdir)


def queue_decisions(state, decisions, dry_run):
    for d in decisions:
        if d.get("decision") != "start":
            continue
        repo, number = split_key(d["pr"])
        key = d["pr"]
        ids = list(d.get("ids") or [])
        if policy_mode(repo) != "run":
            reason = "no repo-policy entry or no local checkout"
            log(f"notify-only {key} ({reason})")
            if not dry_run:
                request_id = "notify-" + key + ":" + ",".join(sorted(ids))
                try:
                    ev.emit(ev.NOTIFY_ONLY, repo, number, request_id, data={"reason": reason})
                except (OSError, ValueError):
                    pass
                alerts.banner_once("notify-only", request_id, "PR has new feedback",
                                   f"{key}: {reason}. Notify only, no run started.")
            continue
        rec = state["prs"].setdefault(key, {"repo": repo, "pr": number, "state": "idle",
                                            "request_id": None, "next_ids": []})
        merged = sorted(set(rec.get("next_ids") or []) | set(ids))
        if dry_run:
            log(f"would {'wait' if rec['state'] == 'running' else 'start'} {key}")
            continue
        if not rec.get("next_ids") and rec["state"] != "running":
            stamp(rec)  # newly queued
        rec["next_ids"] = merged
        # pane data: PR title, and who wrote the comments the next round will handle
        if d.get("title"):
            rec["title"] = d["title"]
        rec["reviewers"] = sorted(set(rec.get("reviewers") or []) | set(d.get("reviewers") or []))
        if rec["state"] == "running":
            log(f"waiting {key} (a run is in progress; starts next round)")
            emit(ev.RUN_WAITING, rec, {"ids": ids})


def note_approvals(state, decisions, dry_run):
    """Keep each PR's approval on its row. An approved PR with no row gets one, since the pane is
    where it shows. A comment waiting out the quiet clock is work to come, so it does not count.
    A PR turning approved gets one banner, unless the poll just sent its ready-to-merge banner
    or a run is starting (its finished banner reports the approval)."""
    if dry_run:
        return
    approved = {d["pr"]: d for d in decisions
                if d.get("review_decision") == "APPROVED" and d.get("decision") != "wait"}
    was_approved = {key for key, rec in state["prs"].items() if rec.get("approved")}
    for key, rec in state["prs"].items():
        rec["approved"] = key in approved  # a PR the poll no longer lists is merged or closed
    for key, d in approved.items():
        rec = state["prs"].get(key)
        if rec is None:
            repo, number = split_key(key)
            rec = state["prs"][key] = {"repo": repo, "pr": number, "state": "idle", "request_id": None,
                                       "next_ids": [], "approved": True}
            stamp(rec)
        if d.get("title"):
            rec["title"] = d["title"]
        if d.get("reviewers"):
            rec["reviewers"] = sorted(set(rec.get("reviewers") or []) | set(d["reviewers"]))
        # A run starting now ends with its own "finished" banner, which already says approved.
        if key not in was_approved and not d.get("notified") and d.get("decision") != "start":
            # Keyed by PR alone: a push dismisses the approval and the bot re-approves, which is
            # the same approval to the user, not news.
            alerts.banner_once("approved", key, f"PR #{rec['pr']} approved",
                               rec.get("title") or key)


def worker_env(repo, worktree, rdir):
    env = config.claude_env(repo=repo, worktree=worktree, allowed_dirs=[rdir])
    env[config.IDENTITY.worker_env_flag] = "1"
    if os.path.isdir(config.NODE_BIN_DIR):
        env["PATH"] = config.NODE_BIN_DIR + os.pathsep + env.get("PATH", "")
    return env


def launch(state, rec, prepare, changes):
    """Start one round for rec. Its queued ids are consumed by the new run."""
    repo, number = rec["repo"], rec["pr"]
    request_id = f"{repo.replace('/', '__')}-{number}-{int(time.time() * 1000)}"
    rdir = run_dir(request_id)
    os.makedirs(os.path.join(rdir, "out"), exist_ok=True)
    wt, err = prepare(repo, number, rdir)
    rec["request_id"] = request_id
    if err:
        finish_run(rec, "failed", {"reason": err})
        # poll already marked these ids seen: keep them and take the one-shot retry
        rec["last_ids"] = list(rec.get("next_ids") or [])
        rec["attempt"] = 1 if rec.pop("retrying", False) else 0
        handle_failure(rec, err)
        if not rec.get("retrying"):
            rec["next_ids"] = []
        log(f"failed ({err}) {repo}#{number}")
        return False
    argv = [sys.executable, pipeline_script(), "run", "--repo", repo, "--pr", str(number),
            "--worktree", wt, "--run-dir", os.path.join(rdir, "out")]
    proc = worker_launch.start_worker(argv, wt, rdir, env=worker_env(repo, wt, rdir))
    ids = rec["next_ids"]
    rec["last_ids"] = list(ids)
    rec["attempt"] = 1 if rec.pop("retrying", False) else 0
    rec["worktree"] = wt
    rec["next_ids"] = []
    rec["run_reviewers"] = rec.pop("reviewers", [])
    rec["state"] = "running"
    stamp(rec)
    emit(ev.RUN_STARTED, rec, {"ids": ids, "pid": proc.pid, "worktree": wt})
    log(f"started {repo}#{number} {request_id} pid {proc.pid}")
    changes.append({"kind": "started", "repo": repo, "pr": number, "request_id": request_id})
    return True


def start_queued(state, prepare, changes):
    queued = [r for _k, r in sorted(state["prs"].items())
              if r.get("next_ids") and r.get("state") != "running"
              and not r.get("retry_hold")]
    if not queued:
        return
    reason = probe.probe_failure(config.STATE_DIR)
    if reason:
        log(f"refusing to start runs: {reason}")
        for rec in queued:
            try:
                ev.emit(ev.PROBE_REFUSED, rec["repo"], rec["pr"], f"probe-{rec['repo']}#{rec['pr']}",
                        data={"reason": reason})
            except (OSError, ValueError):
                pass
        alerts.banner_once("probe", reason, "PR revise watcher not started",
                           f"Hook probe has not passed: {reason}")
        return
    for rec in queued:
        if policy_mode(rec["repo"]) != "run":
            continue
        try:
            launch(state, rec, prepare, changes)
        except (OSError, ValueError) as exc:
            # one bad launch must not drop the other PRs' queued ids
            log(f"watcher: launch failed for {rec['repo']}#{rec['pr']}: {exc}")


# --- tick ---------------------------------------------------------------------------


def tick(dry_run=False, poll_fn=None, prepare=None, due_check=True):
    at = now()
    prepare = prepare or run_worktree.prepare
    state = load_state()
    changes = []
    for r in state["prs"].values():
        r.pop("retry_hold", None)  # holds set last tick end now: those retries may start
    supervise(state, dry_run, changes)
    if not dry_run:
        try:
            safety_monitor.run()
        except Exception as exc:  # the monitor must never fail the tick
            log(f"watcher: safety monitor failed: {exc}")
    if not in_hours(at) or not view_open():
        if not dry_run:
            save_state(state)
        return 0
    reason = "poll"
    if due_check and not dry_run:
        reason = due_reason(state, at.timestamp(), bool(changes))
        if reason is None:
            save_state(state)  # clears retry holds; no network, no other work
            return 0
    try:
        decisions = None
        if reason in POLL_REASONS:
            state["last_poll_at"] = at.timestamp()
            try:
                decisions = (poll_fn or (lambda: poll_mod.poll(dry_run=dry_run)))()
            except (RuntimeError, KeyError, OSError, ValueError) as exc:
                log(f"watcher: poll failed: {exc}")
        if decisions is not None:
            cancel_closed(state, {d["pr"] for d in decisions}, dry_run)
            queue_decisions(state, decisions, dry_run)
            note_approvals(state, decisions, dry_run)
        if dry_run:
            return 0
        start_queued(state, prepare, changes)
    finally:
        # poll marks ids seen and launch may start a worker: persist both even on error
        if not dry_run:
            save_state(state)
    try:
        alerts.update_pill(sum(1 for r in state["prs"].values() if r.get("state") == "running"))
        import workspace  # noqa: E402
        workspace.ensure(restart=False)  # a tick never types into a pane
    except Exception as exc:  # the workspace and pill must never fail the tick
        log(f"watcher: workspace/pill failed: {exc}")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--once", action="store_true", help="run a single tick (the default)")
    p.add_argument("--dry-run", action="store_true", help="print what would happen")
    p.add_argument("--open-window", action="store_true", help="open the manual after-hours window")
    args = p.parse_args(argv)
    if args.open_window:
        print(open_manual_window().isoformat())
        return 0
    return tick(args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
