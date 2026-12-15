#!/usr/bin/env python3
"""Run bookkeeping and supervision for detached workers, shared by the watchers.

Every worker run has a folder <runs_dir>/<safe request id>/ holding run.json
({pid, started_epoch, start_time}). The worker is its own session leader, so its pid is
also its process group id and one signal reaches everything it started.

Pids get reused, so a signal is only sent to a run that is provably still the same process:
pid > 1, and the live process start time equals run.json's start_time. A mismatch means the
pid was reused: never kill, treat the run as already dead. An old run.json with no
start_time is killed only if the pid is a process-group leader (pgid == pid); else dead.

  safe_id / run_dir / worktree_dir   paths for a request id (ids are sanitized)
  read_run / write_run               run.json
  pid_alive / kill_group             liveness (reaps our own zombies) and TERM-then-KILL
  timeout_seconds(...)               env override in seconds, else the configured minutes
  read_progress / timeout_info       optional progress.json ({step, finished}) and the
                                     facts a timeout alert shows
  retry_request_id(...)              id for the one retry a timeout schedules
  supervise(...)                     kill timed-out runs, fail runs that died silently
  supervise_tick(...)                liveness snapshot + supervise; a watcher calls it on
                                     every tick, in or out of active hours (no Claude use)
"""
import json
import os
import re
import signal
import time

from proc_identity import process_start_time


def safe_id(request_id):
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", request_id).lstrip(".")
    return cleaned or "_"


def run_dir(runs_dir, request_id):
    return os.path.join(runs_dir, safe_id(request_id))


def worktree_dir(runs_dir, request_id):
    return os.path.join(run_dir(runs_dir, request_id), "wt")


def read_run(runs_dir, request_id):
    try:
        with open(os.path.join(run_dir(runs_dir, request_id), "run.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def write_run(rdir, pid, started_epoch=None):
    run = {"pid": pid, "started_epoch": time.time() if started_epoch is None else started_epoch}
    start_time = process_start_time(pid)
    if start_time:
        run["start_time"] = start_time
    with open(os.path.join(rdir, "run.json"), "w", encoding="utf-8") as fh:
        json.dump(run, fh)


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie child of this process still answers signal 0; reap it if ours.
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
        if done == pid:
            return False
    except ChildProcessError:
        pass
    return True


def safe_to_kill(pid, start_time=None):
    """True only when signalling pid's group cannot hit an unrelated process."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
        return False
    live = process_start_time(pid)
    if live is None:
        return False
    if start_time:
        return live == start_time
    try:  # legacy run.json without a start time: only a group leader
        return os.getpgid(pid) == pid
    except OSError:
        return False


def kill_group(pid, start_time=None):
    """TERM-then-KILL the run's process group, only if safe_to_kill; else do nothing."""
    if not safe_to_kill(pid, start_time):
        return
    for sig, wait in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 3.0)):
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.time() + wait
        while time.time() < deadline:
            if not pid_alive(pid):
                return
            time.sleep(0.1)


def timeout_seconds(override, default_minutes):
    """`override` is the env value in seconds (None or "" = use default_minutes)."""
    return float(override) if override else default_minutes * 60


def read_progress(runs_dir, request_id):
    """Optional <run dir>/progress.json written by a worker that has steps: {step, finished}.
    A worker without it (a watcher with no steps) reads as {}."""
    try:
        with open(os.path.join(run_dir(runs_dir, request_id), "progress.json"),
                  encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {k: data[k] for k in ("step", "finished") if data.get(k) is not None} \
        if isinstance(data, dict) else {}


def timeout_info(runs_dir, request_id, run, limit_seconds, now=None):
    """What a timeout alert and event carry. step and finished are present only when the
    worker reported them."""
    now = time.time() if now is None else now
    info = {"limit_minutes": round(limit_seconds / 60, 2),
            "elapsed_minutes": round((now - run["started_epoch"]) / 60, 1)}
    if info["limit_minutes"] == int(info["limit_minutes"]):
        info["limit_minutes"] = int(info["limit_minutes"])
    info.update(read_progress(runs_dir, request_id))
    return info


def retry_request_id(request_id):
    """Id of the single retry after a timeout, or None when this request is already one
    (a second timeout alerts again but does not loop forever)."""
    if re.search(r"-retry\d+$", request_id):
        return None
    return f"{request_id}-retry1"


def supervise(entries, alive_before, dry_run, changes, runs_dir, limit, fail, log,
              running_state="running", on_timeout=None):
    """Kill timed-out runs; fail runs that died silently. Returns request ids freed.

    entries       current queue entries; only those in running_state with a run.json count
    alive_before  request id -> whether its worker was alive when the tick began
    fail(entry, reason)  records the failure (writes the event) for the watcher
    log(msg)      reports what happened (or, in dry_run, what would)
    on_timeout(entry, info)  optional; replaces fail(entry, "timeout") so the watcher can
                  write the timeout event with info and schedule the retry
    """
    freed = set()
    for e in entries:
        rid = e["request_id"]
        run = read_run(runs_dir, rid)
        if e["state"] != running_state or not run:
            continue
        if alive_before.get(rid):
            if time.time() - run["started_epoch"] <= limit:
                continue
            if dry_run:
                log(f"would time out {e['repo']}#{e['pr']} {rid}")
                continue
            kill_group(run["pid"], run.get("start_time"))
            reason = "timeout"
            if on_timeout:
                info = timeout_info(runs_dir, rid, run, limit)
                on_timeout(e, info)
                log(f"failed ({reason}) {e['repo']}#{e['pr']} {rid}")
                changes.append({"kind": "failed", "repo": e["repo"], "pr": e["pr"],
                                "request_id": rid, "reason": reason})
                freed.add(rid)
                continue
        else:
            if dry_run:
                log(f"would fail dead run {e['repo']}#{e['pr']} {rid}")
                continue
            reason = "worker exited without a result"
        fail(e, reason)
        log(f"failed ({reason}) {e['repo']}#{e['pr']} {rid}")
        changes.append({"kind": "failed", "repo": e["repo"], "pr": e["pr"],
                        "request_id": rid, "reason": reason})
        freed.add(rid)
    return freed


def supervise_tick(read_entries, dry_run, changes, runs_dir, limit, fail, log,
                   running_state="running", on_timeout=None):
    """The supervision step of a tick. Run it on EVERY tick, all day, not only in active
    hours: a stuck run must die and a dead worker must fail whatever the clock says.

    read_entries()  returns the current queue entries (called fresh for each phase)
    Returns (alive, freed): request id -> alive at tick start, and the ids freed.
    Pure bookkeeping and signals; it never starts work and never invokes Claude.
    """
    alive = {}
    for e in read_entries():
        run = read_run(runs_dir, e["request_id"])
        alive[e["request_id"]] = bool(run) and pid_alive(run["pid"])
    freed = supervise(read_entries(), alive, dry_run, changes, runs_dir, limit, fail, log,
                      running_state, on_timeout)
    return alive, freed
