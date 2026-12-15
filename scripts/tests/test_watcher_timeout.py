"""Timeout alert, timeout event and retry in the shared watcher core, plus the review
watcher's wiring: its own 30-minute limit, a distinct alert, a separate report count.
"""
import json
import os
import pathlib
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "watcher-core"))

import alert_kit  # noqa: E402
import event_log  # noqa: E402
import run_supervision  # noqa: E402
from test_review_watcher_alerts import Rig, SEEN, READY, REPO  # noqa: E402
from test_review_watcher_report import EVENTS, REPORT  # noqa: E402

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
REVIEW = SCRIPTS / "review-watcher"


# --- shared core -------------------------------------------------------------


def test_timeout_message_names_limit_step_and_finished_count():
    msg = alert_kit.timeout_message("PR 21348", 30, step="reply drafting", finished=4)
    assert msg == ("PR 21348 hit the 30-minute limit. Limit may be too tight. "
                   "Step running: reply drafting. Comments finished: 4.")


def test_timeout_message_omits_step_and_finished_when_not_known():
    msg = alert_kit.timeout_message("PR #7", 30)
    assert msg == "PR #7 hit the 30-minute limit. Limit may be too tight."
    assert alert_kit.timeout_message("PR #7", 30, finished=0).endswith("Comments finished: 0.")


def _overdue_run(tmp_path, progress=None):
    runs = str(tmp_path / "runs")
    rdir = run_supervision.run_dir(runs, "q1")
    os.makedirs(rdir)
    slow = subprocess.Popen(["sleep", "60"], start_new_session=True)
    run_supervision.write_run(rdir, slow.pid, started_epoch=time.time() - 3600)
    if progress:
        (pathlib.Path(rdir) / "progress.json").write_text(json.dumps(progress))
    return runs, slow


def test_supervise_timeout_reports_info_with_optional_step_and_finished(tmp_path):
    runs, slow = _overdue_run(tmp_path, {"step": "replies", "finished": 3})
    entries = [{"request_id": "q1", "repo": "o/r", "pr": 1, "state": "running"}]
    got, failed, changes = [], [], []
    try:
        freed = run_supervision.supervise(
            entries, {"q1": True}, False, changes, runs, 30 * 60,
            lambda e, r: failed.append(r), lambda m: None,
            on_timeout=lambda e, info: got.append(info))
        slow.wait(timeout=10)
    finally:
        if slow.poll() is None:
            run_supervision.kill_group(slow.pid)
    assert freed == {"q1"} and failed == []
    assert got[0]["limit_minutes"] == 30 and got[0]["step"] == "replies"
    assert got[0]["finished"] == 3
    assert changes[0]["reason"] == "timeout"


def test_supervise_timeout_without_progress_omits_step_and_finished(tmp_path):
    runs, slow = _overdue_run(tmp_path)
    got = []
    try:
        run_supervision.supervise(
            [{"request_id": "q1", "repo": "o/r", "pr": 1, "state": "running"}],
            {"q1": True}, False, [], runs, 60, lambda e, r: None, lambda m: None,
            on_timeout=lambda e, info: got.append(info))
        slow.wait(timeout=10)
    finally:
        if slow.poll() is None:
            run_supervision.kill_group(slow.pid)
    assert "step" not in got[0] and "finished" not in got[0]


def test_retry_is_scheduled_once():
    assert run_supervision.retry_request_id("abc") == "abc-retry1"
    assert run_supervision.retry_request_id("abc-retry1") is None


def test_timeout_data_marks_the_event_and_reducer_flags_the_entry(tmp_path):
    data = event_log.timeout_data({"limit_minutes": 30, "elapsed_minutes": 31.0,
                                   "step": None, "finished": 2})
    assert data == {"reason": "timeout", "timeout": True, "limit_minutes": 30,
                    "elapsed_minutes": 31.0, "finished": 2}
    spec = event_log.EventSpec(
        event_types=("request_seen", "failed"), states=("queued", "failed"),
        terminal=("failed",), transitions={"failed": "failed"},
        timestamp_fields={"failed": "failed_at"}, reasons={"failed": "failed_reason"})
    log = event_log.EventLog(str(tmp_path / "e.jsonl"), spec, lambda a, b: 0)
    evs = [
        {"ts": SEEN, "type": "request_seen", "repo": REPO, "pr": 1, "request_id": "a", "data": {}},
        {"ts": READY, "type": "failed", "repo": REPO, "pr": 1, "request_id": "a", "data": data},
        {"ts": SEEN, "type": "request_seen", "repo": REPO, "pr": 2, "request_id": "b", "data": {}},
        {"ts": READY, "type": "failed", "repo": REPO, "pr": 2, "request_id": "b",
         "data": {"reason": "boom"}},
    ]
    by = {e["request_id"]: e for e in log.reduce(evs)}
    assert by["a"]["timed_out"] and by["a"]["timeout_finished"] == 2
    assert by["a"]["failed_reason"] == "timeout"
    assert not by["b"].get("timed_out")


# --- per-watcher limit -------------------------------------------------------


def _show(script, key, home_var, tmp_path):
    env = dict(os.environ, **{home_var: str(tmp_path)})
    out = subprocess.run([sys.executable, str(script), "show", key], capture_output=True,
                         text=True, env=env, check=True).stdout
    return json.loads(out)


def test_each_watcher_has_its_own_30_minute_limit(tmp_path):
    assert _show(REVIEW / "config.py", "REVIEW_TIMEOUT_MINUTES", "REVIEW_WATCHER_HOME", tmp_path) == 30
    assert _show(SCRIPTS / "pr-revise-watcher" / "config.py", "RUN_TIMEOUT_MINUTES",
                 "PR_REVISE_WATCHER_HOME", tmp_path) == 30
    core = (SCRIPTS / "watcher-core" / "run_supervision.py").read_text()
    assert "TIMEOUT_MINUTES" not in core


# --- review watcher: alert, retry, report ------------------------------------


def test_timeout_alert_is_distinct_and_immediate(tmp_path):
    rig = Rig(tmp_path)
    rig.event("request_seen", 11, "r1", SEEN, {"title": "t"})
    rig.event("failed", 11, "r1", READY,
              {"reason": "timeout", "timeout": True, "limit_minutes": 30,
               "step": "triage", "finished": 5})
    rig.tick()
    banners = rig.banners()
    assert len(banners) == 1
    assert "PR #11 hit the 30-minute limit. Limit may be too tight." in banners[0]
    assert "Step running: triage." in banners[0] and "Comments finished: 5." in banners[0]
    assert "Review failed" not in banners[0]
    rig.tick()
    assert len(rig.banners()) == 1


def test_first_timeout_alerts_and_retry_is_scheduled(tmp_path):
    """Drives the watcher's record_timeout the way supervise does."""
    code = (
        "import sys; sys.path.insert(0, %r)\n"
        "import watcher, events\n"
        "events.append('request_seen','acme/app',11,'r1')\n"
        "e=[x for x in events.reduce_events(events.read())][0]\n"
        "watcher.record_timeout(e, {'limit_minutes': 30, 'elapsed_minutes': 31.0})\n"
        "print(sorted((x['request_id'],x['state'],bool(x.get('timed_out'))) for x in events.reduce_events(events.read())))\n"
    ) % str(REVIEW)
    rig = Rig(tmp_path)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=rig.env, check=True).stdout.strip()
    assert out == "[('r1', 'failed', True), ('r1-retry1', 'queued', False)]"
    # the alert for it fires on the next tick without waiting
    rig.tick()
    # (the retry itself fails here: no local checkout in the test rig)
    assert sum("30-minute limit" in b for b in rig.banners()) == 1


def test_timeout_retry_keeps_the_original_request_data(tmp_path):
    code = (
        "import sys; sys.path.insert(0, %r)\n"
        "import watcher, events\n"
        "events.append('request_seen','acme/app',11,'r1',head_sha='abc',data={'title':'Fix it'})\n"
        "e=events.reduce_events(events.read())[0]\n"
        "watcher.record_timeout(e, {'limit_minutes': 30, 'elapsed_minutes': 31.0})\n"
        "r=[x for x in events.read() if x['request_id']=='r1-retry1'][0]\n"
        "print(r['data'], r.get('head_sha'))\n"
    ) % str(REVIEW)
    rig = Rig(tmp_path)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=rig.env, check=True).stdout.strip()
    assert out == "{'title': 'Fix it'} abc"


def test_report_counts_timeouts_separately_from_failures(tmp_path):
    env = dict(os.environ, REVIEW_WATCHER_HOME=str(tmp_path))

    def ev(*a):
        subprocess.run([sys.executable, str(EVENTS), "append", *a], check=True,
                       capture_output=True, env=env)
    for pr, rid, data in ((1, "a", {"reason": "timeout", "timeout": True, "limit_minutes": 30}),
                          (2, "b", {"reason": "boom"}),
                          (3, "c", {"reason": "timeout", "timeout": True, "limit_minutes": 30})):
        ev("request_seen", "--repo", REPO, "--pr", str(pr), "--request-id", rid, "--ts", SEEN)
        ev("failed", "--repo", REPO, "--pr", str(pr), "--request-id", rid, "--ts", READY,
           "--data", json.dumps(data))
    out = subprocess.run([sys.executable, str(REPORT), "--json"], capture_output=True,
                         text=True, env=env, check=True).stdout
    data = json.loads(out)
    assert data["timeouts"] == 2 and data["failures"] == 1
    text = subprocess.run([sys.executable, str(REPORT)], capture_output=True, text=True,
                          env=env, check=True).stdout
    assert "Timeouts: 2  Failures (other): 1" in text
