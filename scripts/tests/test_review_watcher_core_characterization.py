"""Characterization tests for the review watcher's reusable parts.

Written BEFORE the shared watcher core was extracted and kept unchanged after:
they pin the behavior of the event log, alerts helpers, run supervision, active
hours (plus the manual window), worker launch and the queue view as seen through
the review-watcher modules. They run the real modules in process against a temp
state directory; gh, cmux, notify and claude are stub scripts or never reached.
"""

import io
import json
import os
import pathlib
import signal
import stat
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

WATCHER_DIR = pathlib.Path(__file__).resolve().parents[1] / "review-watcher"

from review_watcher_modules import load_review_watcher_modules  # noqa: E402

# Loaded in isolation: pr-revise-watcher has bare-named alerts/config/watcher too.
(alerts, config, events, manual_window, office_minutes, open_requests, queue_view,
 watcher) = load_review_watcher_modules(
    "alerts", "config", "events", "manual_window", "office_minutes", "open_requests",
    "queue_view", "watcher")

PT = ZoneInfo("America/Los_Angeles")
# 2026-11-04 is a Wednesday; 2026-11-07 a Saturday.
T0 = "2026-11-04T10:00:00-08:00"


def pt(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=PT)


def executable(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.fixture
def state(tmp_path, monkeypatch):
    """Point every config path at a temp state directory."""
    home = tmp_path / "state"
    monkeypatch.setattr(config, "STATE_DIR", str(home))
    monkeypatch.setattr(config, "RUNS_DIR", str(home / "runs"))
    monkeypatch.setattr(config, "EVENT_LOG_PATH", str(home / "events.jsonl"))
    monkeypatch.setattr(config, "STATE_PATH", str(home / "state.json"))
    monkeypatch.setattr(config, "VIEW_PID_FILE", str(home / "view.pid"))
    for var in ("REVIEW_WATCHER_NOW", "REVIEW_WATCHER_TIMEOUT_SECONDS",
                "REVIEW_WATCHER_CMUX", "REVIEW_WATCHER_NOTIFY", "REVIEW_WATCHER_ALERTER"):
        monkeypatch.delenv(var, raising=False)
    return home


# === event log ===============================================================


def test_event_types_states_and_terminal_are_pinned():
    assert events.EVENT_TYPES == (
        "request_seen", "review_started", "review_ready", "reminded",
        "approved", "posted", "failed", "dismissed", "tool_denied", "cmux_probe")
    assert events.STATES == ("queued", "running", "ready", "reminded", "approved",
                             "posted", "failed", "dismissed")
    assert events.TERMINAL == ("posted", "failed", "dismissed")


def test_read_of_missing_log_is_empty(state):
    assert events.read() == []


def test_append_writes_one_compact_jsonl_line_and_creates_the_directory(state):
    ev, created = events.append("request_seen", "acme/app", 5, request_id="r1",
                                head_sha="abc", ts=T0, data={"title": "t"})
    assert created is True
    assert ev == {"ts": T0, "type": "request_seen", "repo": "acme/app", "pr": 5,
                  "request_id": "r1", "head_sha": "abc", "data": {"title": "t"}}
    raw = pathlib.Path(config.EVENT_LOG_PATH).read_text()
    assert raw == json.dumps(ev, separators=(",", ":")) + "\n"
    assert events.read() == [ev]


def test_append_omits_head_sha_when_absent_and_defaults_data_and_ts(state):
    ev, _ = events.append("request_seen", "acme/app", 5, request_id="r1")
    assert "head_sha" not in ev and ev["data"] == {}
    assert datetime.fromisoformat(ev["ts"]).tzinfo is not None


def test_duplicate_request_seen_is_not_written_again(state):
    first, c1 = events.append("request_seen", "acme/app", 5, request_id="r1", ts=T0)
    again, c2 = events.append("request_seen", "acme/app", 5, request_id="r1", ts="2026-11-04T11:00:00-08:00")
    assert (c1, c2) == (True, False)
    assert again == first
    assert len(events.read()) == 1


def test_request_seen_without_id_generates_twelve_hex_chars(state):
    ev, _ = events.append("request_seen", "acme/app", 5)
    assert len(ev["request_id"]) == 12
    int(ev["request_id"], 16)


def test_same_request_id_on_another_pr_is_a_separate_request(state):
    events.append("request_seen", "acme/app", 5, request_id="r1")
    _, created = events.append("request_seen", "acme/app", 6, request_id="r1")
    assert created is True


def test_later_event_without_id_attaches_to_latest_request_of_that_pr(state):
    events.append("request_seen", "acme/app", 5, request_id="r1")
    events.append("request_seen", "acme/app", 5, request_id="r2")
    events.append("request_seen", "acme/app", 6, request_id="other")
    ev, _ = events.append("review_started", "acme/app", 5)
    assert ev["request_id"] == "r2"


def test_later_event_without_any_request_raises(state):
    with pytest.raises(ValueError, match="no request for acme/app#5"):
        events.append("review_started", "acme/app", 5)


def test_unknown_event_type_raises_and_writes_nothing(state):
    with pytest.raises(ValueError, match="unknown event type"):
        events.append("bogus", "acme/app", 5, request_id="r1")
    assert events.read() == []


def test_cmux_probe_with_its_own_id_needs_no_request(state):
    ev, created = events.append("cmux_probe", "_system", 0, request_id="cmux-probe")
    assert created is True and ev["request_id"] == "cmux-probe"
    assert events.reduce_events(events.read()) == []


def _log(*rows):
    out = []
    for etype, rid, ts, extra in rows:
        out.append({"ts": ts, "type": etype, "repo": "acme/app", "pr": 5,
                    "request_id": rid, "data": extra or {}})
    return out


def test_reduce_walks_a_request_through_every_state():
    now = pt(2026, 11, 4, 12)
    for etype, expected, field in (
        ("review_started", "running", "started_at"), ("review_ready", "ready", "ready_at"),
        ("reminded", "reminded", "reminded_at"), ("approved", "approved", "approved_at"),
        ("posted", "posted", "posted_at"), ("failed", "failed", "failed_at"),
        ("dismissed", "dismissed", "dismissed_at"),
    ):
        (e,) = events.reduce_events(_log(("request_seen", "r1", T0, None),
                                         (etype, "r1", "2026-11-04T10:30:00-08:00", None)), now)
        assert e["state"] == expected
        assert e[field] == "2026-11-04T10:30:00-08:00"


def test_reduce_entry_shape_and_defaults():
    (e,) = events.reduce_events(
        [{"ts": T0, "type": "request_seen", "repo": "acme/app", "pr": 5, "request_id": "r1",
          "head_sha": "abc", "data": {"title": "T"}}], pt(2026, 11, 4, 10, 30))
    assert e == {"request_id": "r1", "repo": "acme/app", "pr": 5, "head_sha": "abc",
                 "state": "queued", "requested_at": T0, "denied_tool_calls": 0,
                 "failed_reason": None, "title": "T", "wait_office_minutes": 30}


def test_terminal_state_is_sticky_and_freezes_the_wait():
    log = _log(("request_seen", "r1", T0, None),
               ("posted", "r1", "2026-11-04T10:20:00-08:00", None),
               ("review_ready", "r1", "2026-11-04T10:40:00-08:00", None))
    (e,) = events.reduce_events(log, pt(2026, 11, 4, 17))
    assert e["state"] == "posted" and e["wait_office_minutes"] == 20
    assert "ready_at" not in e


def test_failed_reason_comes_from_event_data():
    log = _log(("request_seen", "r1", T0, None),
               ("failed", "r1", "2026-11-04T10:20:00-08:00", {"reason": "timeout"}))
    (e,) = events.reduce_events(log, pt(2026, 11, 4, 11))
    assert e["failed_reason"] == "timeout"


def test_tool_denied_counts_even_after_a_terminal_event_and_ignores_unknown_requests():
    log = _log(("request_seen", "r1", T0, None), ("failed", "r1", T0, None),
               ("tool_denied", "r1", T0, None), ("tool_denied", "r1", T0, None),
               ("tool_denied", "ghost", T0, None), ("review_started", "ghost", T0, None))
    (e,) = events.reduce_events(log, pt(2026, 11, 4, 11))
    assert e["denied_tool_calls"] == 2


def test_repeated_request_seen_in_the_log_keeps_the_first():
    log = _log(("request_seen", "r1", T0, {"title": "first"}),
               ("request_seen", "r1", "2026-11-04T11:00:00-08:00", {"title": "second"}))
    (e,) = events.reduce_events(log, pt(2026, 11, 4, 12))
    assert e["title"] == "first" and e["requested_at"] == T0


def test_reduce_keeps_request_order_of_first_appearance():
    log = _log(("request_seen", "b", T0, None), ("request_seen", "a", T0, None))
    assert [e["request_id"] for e in events.reduce_events(log, pt(2026, 11, 4, 11))] == ["b", "a"]


def test_parse_ts_naive_gets_local_zone_and_aware_is_kept():
    assert events.parse_ts("2026-11-04T10:00:00").tzinfo is not None
    assert events.parse_ts(T0).utcoffset() == timedelta(hours=-8)


def test_now_iso_is_utc_seconds_precision():
    value = events.now_iso()
    assert value.endswith("+00:00") and "." not in value


def test_cli_log_path_prints_the_configured_path(state, capsys):
    assert events.main(["log-path"]) == 0
    assert capsys.readouterr().out.strip() == config.EVENT_LOG_PATH


def test_cli_append_prints_id_then_exists_on_repeat(state, capsys):
    argv = ["append", "request_seen", "--repo", "acme/app", "--pr", "5", "--request-id", "r1"]
    assert events.main(argv) == 0
    assert capsys.readouterr().out.strip() == "r1"
    assert events.main(argv) == 0
    assert capsys.readouterr().out.strip() == "exists r1"


def test_cli_append_without_request_exits_1(state, capsys):
    rc = events.main(["append", "review_started", "--repo", "acme/app", "--pr", "5"])
    assert rc == 1
    assert "no request for acme/app#5" in capsys.readouterr().err


def test_cli_state_text_and_empty(state, capsys):
    assert events.main(["state"]) == 0
    assert capsys.readouterr().out.strip() == "(no requests)"
    events.append("request_seen", "acme/app", 5, request_id="r1", ts=T0)
    events.main(["state", "--now", "2026-11-04T11:00:00-08:00"])
    assert capsys.readouterr().out.strip() == "acme/app#5  r1  queued    wait 60m"


# === alerts helpers ==========================================================


CMUX_STUB = """#!/bin/bash
echo "$*" >> "$FAKE_CMUX_LOG"
[ "$1" = "list-workspaces" ] && printf '%s\\n' "$FAKE_CMUX_LISTING"
[ -n "$FAKE_CMUX_FAIL" ] && exit 1
exit 0
"""


@pytest.fixture
def cmux_rig(tmp_path, monkeypatch, state):
    log = tmp_path / "cmux.log"
    log.write_text("")
    monkeypatch.setenv("REVIEW_WATCHER_CMUX", str(executable(tmp_path / "cmux", CMUX_STUB)))
    monkeypatch.setenv("FAKE_CMUX_LOG", str(log))
    monkeypatch.setenv("FAKE_CMUX_LISTING", "* workspace:3  🦉 Review Queue\n  workspace:4  other")
    monkeypatch.delenv("FAKE_CMUX_FAIL", raising=False)
    return log


def test_alert_constants_are_pinned():
    assert alerts.WORKSPACE_TITLE == "🦉 Review Queue"
    assert alerts.LEGACY_WORKSPACE_TITLES == ("Review Watcher", "Reviews")
    assert (alerts.GROUP, alerts.PILL_KEY, alerts.PILL_ICON, alerts.PILL_COLOR) == (
        "reviews", "reviews", "eye", "#8B5CF6")
    assert alerts.READY_STATES == ("ready", "reminded")
    assert (alerts.CMUX_TIMEOUT_SECONDS, alerts.NOTIFY_TIMEOUT_SECONDS) == (3, 10)
    assert alerts.alerts_path().endswith("alerts.json")


def test_workspace_titled_finds_ref_by_title_substring():
    listing = "* workspace:3  Review Watcher\n  workspace:12  Reviews old\nnoise"
    assert alerts.workspace_titled("Review Watcher", listing) == "workspace:3"
    assert alerts.workspace_titled("Reviews", listing) == "workspace:12"
    assert alerts.workspace_titled("Nope", listing) is None
    assert alerts.workspace_titled("x", None) is None
    assert alerts.workspace_titled("Review Watcher", "Review Watcher no ref") is None


def test_binaries_honor_env_overrides(monkeypatch):
    monkeypatch.setenv("REVIEW_WATCHER_CMUX", "/x/cmux")
    monkeypatch.setenv("REVIEW_WATCHER_NOTIFY", "/x/notify")
    monkeypatch.setenv("REVIEW_WATCHER_ALERTER", "/x/alerter")
    assert (alerts.cmux_bin(), alerts.notify_bin(), alerts.alerter_bin()) == (
        "/x/cmux", "/x/notify", "/x/alerter")
    monkeypatch.setenv("REVIEW_WATCHER_ALERTER", "")
    assert alerts.alerter_bin() is None
    monkeypatch.delenv("REVIEW_WATCHER_NOTIFY")
    assert alerts.notify_bin().endswith("scripts/notify/notify.sh")


def test_cmux_returns_stdout_or_none_on_failure(cmux_rig, monkeypatch):
    assert "workspace:3" in alerts.cmux("list-workspaces")
    monkeypatch.setenv("FAKE_CMUX_FAIL", "1")
    assert alerts.cmux("list-workspaces") is None
    monkeypatch.setenv("REVIEW_WATCHER_CMUX", "/does/not/exist")
    assert alerts.cmux("list-workspaces") is None


def test_cmux_timeout_returns_none(cmux_rig, tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "CMUX_TIMEOUT_SECONDS", 0.3)
    monkeypatch.setenv("REVIEW_WATCHER_CMUX", str(executable(tmp_path / "slow", "#!/bin/sh\nsleep 5\n")))
    started = time.time()
    assert alerts.cmux("list-workspaces") is None
    assert time.time() - started < 3


def test_reviews_workspace_prefers_current_title_then_legacy(cmux_rig, monkeypatch):
    assert alerts.reviews_workspace() == "workspace:3"
    monkeypatch.setenv("FAKE_CMUX_LISTING", "  workspace:9  Reviews")
    assert alerts.reviews_workspace() == "workspace:9"
    monkeypatch.setenv("FAKE_CMUX_LISTING", "  workspace:9  Else")
    assert alerts.reviews_workspace() is None


def test_update_pill_sets_count_of_ready_and_reminded(cmux_rig):
    entries = [{"state": "ready"}, {"state": "reminded"}, {"state": "running"}, {"state": "queued"}]
    assert alerts.update_pill(entries, "workspace:3") == 2
    assert cmux_rig.read_text().strip() == (
        "set-status reviews 2 ready --icon eye --color #8B5CF6 --workspace workspace:3")


def test_update_pill_clears_at_zero_and_skips_without_workspace(cmux_rig, monkeypatch):
    assert alerts.update_pill([{"state": "running"}], "workspace:3") == 0
    assert cmux_rig.read_text().strip() == "clear-status reviews --workspace workspace:3"
    cmux_rig.write_text("")
    monkeypatch.setenv("FAKE_CMUX_LISTING", "")
    assert alerts.update_pill([{"state": "ready"}]) == 1
    assert cmux_rig.read_text().strip() == "list-workspaces"


def test_click_command_activates_cmux_and_selects_workspace(monkeypatch):
    monkeypatch.setenv("REVIEW_WATCHER_CMUX", "/x/my cmux")
    assert alerts.click_command("workspace:3") == "open -a cmux && '/x/my cmux' select-workspace --workspace workspace:3"
    assert alerts.click_command(None) == "open -a cmux"


def test_plain_banner_goes_through_notify_with_group_and_click_command(tmp_path, monkeypatch):
    log = tmp_path / "notify.log"
    monkeypatch.setenv("FAKE_NOTIFY_LOG", str(log))
    monkeypatch.setenv("REVIEW_WATCHER_NOTIFY",
                       str(executable(tmp_path / "notify", '#!/bin/bash\nprintf "%s|" "$@" >> "$FAKE_NOTIFY_LOG"\n')))
    monkeypatch.setenv("REVIEW_WATCHER_CMUX", "/x/cmux")
    monkeypatch.setenv("REVIEW_WATCHER_ALERTER", "")
    alerts.banner("T", "M", "workspace:3", actionable=True)  # no alerter: falls back to plain
    assert log.read_text() == ("--title|T|--message|M|--group|reviews|--execute|"
                               "open -a cmux && /x/cmux select-workspace --workspace workspace:3|")


def test_actionable_banner_with_alerter_launches_banner_actions_detached(tmp_path, monkeypatch):
    seen = {}

    def fake_popen(args, **kw):
        seen["args"], seen["kw"] = args, kw

    monkeypatch.setenv("REVIEW_WATCHER_ALERTER", "/x/alerter")
    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    alerts.banner("T", "M", "workspace:3", actionable=True, pr=7)
    assert seen["args"] == [sys.executable, alerts.BANNER_ACTIONS, "--title", "T",
                            "--message", "M", "--pr", "7"]
    assert seen["kw"]["start_new_session"] is True
    assert os.path.basename(alerts.BANNER_ACTIONS) == "banner_actions.py"


def test_banner_never_raises_when_notify_is_missing(monkeypatch):
    monkeypatch.setenv("REVIEW_WATCHER_NOTIFY", "/does/not/exist")
    alerts.banner("T", "M", None)


def test_alerted_state_round_trips_and_survives_garbage(state):
    assert alerts.load_alerted() == {"ready": [], "failed": []}
    alerts.save_alerted({"ready": ["a"], "failed": ["b"]})
    assert json.loads(pathlib.Path(alerts.alerts_path()).read_text()) == {"ready": ["a"], "failed": ["b"]}
    assert alerts.load_alerted() == {"ready": ["a"], "failed": ["b"]}
    assert not pathlib.Path(alerts.alerts_path() + ".tmp").exists()
    pathlib.Path(alerts.alerts_path()).write_text("{not json")
    assert alerts.load_alerted() == {"ready": [], "failed": []}


def test_run_announces_ready_once_and_writes_dedup_state(cmux_rig, tmp_path, monkeypatch, state):
    log = tmp_path / "notify.log"
    monkeypatch.setenv("FAKE_NOTIFY_LOG", str(log))
    monkeypatch.setenv("REVIEW_WATCHER_NOTIFY",
                       str(executable(tmp_path / "notify", '#!/bin/bash\nprintf "%s|" "$@" >> "$FAKE_NOTIFY_LOG"\n')))
    monkeypatch.setenv("REVIEW_WATCHER_ALERTER", "")
    events.append("request_seen", "acme/app", 5, request_id="r1", ts=T0, data={"title": "Fix it"})
    events.append("review_ready", "acme/app", 5, request_id="r1", ts="2026-11-04T10:10:00-08:00")
    now = events.parse_ts("2026-11-04T10:20:00-08:00")
    alerts.run(now)
    assert "--title|Review ready: run review-open|--message|PR #5 review ready: Fix it|" in log.read_text()
    assert alerts.load_alerted()["ready"] == ["r1"]
    log.write_text("")
    alerts.run(now)
    assert log.read_text() == ""  # dedup: same readiness never re-announced


# === active hours ============================================================


@pytest.mark.parametrize("at,expected", [
    (pt(2026, 11, 4, 8, 49), False), (pt(2026, 11, 4, 8, 50), True),
    (pt(2026, 11, 4, 12), True), (pt(2026, 11, 4, 17, 59), True),
    (pt(2026, 11, 4, 18, 0), False), (pt(2026, 11, 7, 12), False),
    (pt(2026, 11, 8, 12), False), (pt(2026, 11, 9, 9), True),
])
def test_in_active_window_edges(at, expected, monkeypatch):
    from datetime import time
    # Pin the old business-hours window so the edge logic stays covered.
    monkeypatch.setattr(config, "ACTIVE_WINDOW_START", time(8, 50))
    monkeypatch.setattr(config, "ACTIVE_WINDOW_END", time(18, 0))
    monkeypatch.setattr(config, "ACTIVE_WEEKDAYS", (0, 1, 2, 3, 4))
    assert office_minutes.in_active_window(at) is expected


@pytest.mark.parametrize("at", [
    pt(2026, 11, 4, 0, 0), pt(2026, 11, 4, 3), pt(2026, 11, 4, 23, 59),
    pt(2026, 11, 7, 12), pt(2026, 11, 8, 2),
])
def test_in_active_window_is_always_on_by_default(at):
    assert office_minutes.in_active_window(at) is True


def test_in_active_window_converts_other_zones_to_the_configured_one(monkeypatch):
    from datetime import time
    monkeypatch.setattr(config, "ACTIVE_WINDOW_START", time(8, 50))
    monkeypatch.setattr(config, "ACTIVE_WINDOW_END", time(18, 0))
    utc = pt(2026, 11, 4, 8, 50).astimezone(timezone.utc)
    assert office_minutes.in_active_window(utc) is True
    assert office_minutes.in_active_window(pt(2026, 11, 4, 8, 49).astimezone(timezone.utc)) is False


def test_office_minutes_follow_config_hours_and_weekdays(monkeypatch):
    from datetime import time
    monkeypatch.setattr(config, "OFFICE_HOURS_START", time(10, 0))
    monkeypatch.setattr(config, "OFFICE_HOURS_END", time(12, 0))
    assert office_minutes.office_minutes(pt(2026, 11, 4, 8), pt(2026, 11, 4, 20)) == 120
    monkeypatch.setattr(config, "WEEKDAYS", (5,))  # Saturday only
    assert office_minutes.office_minutes(pt(2026, 11, 4, 8), pt(2026, 11, 4, 20)) == 0
    assert office_minutes.office_minutes(pt(2026, 11, 7, 8), pt(2026, 11, 7, 20)) == 120
    # The active window follows ACTIVE_WEEKDAYS, not the office WEEKDAYS.
    assert office_minutes.in_active_window(pt(2026, 11, 4, 12)) is True
    monkeypatch.setattr(config, "ACTIVE_WEEKDAYS", (5,))
    assert office_minutes.in_active_window(pt(2026, 11, 4, 12)) is False
    assert office_minutes.in_active_window(pt(2026, 11, 7, 12)) is True


def test_office_minutes_tz_is_the_configured_zone():
    assert office_minutes.TZ == PT


def test_manual_window_closed_until_opened(state):
    assert manual_window.until() is None
    assert manual_window.is_open(pt(2026, 11, 7, 12)) is False


def test_manual_window_extend_opens_for_the_configured_minutes_and_never_shortens(state):
    now = pt(2026, 11, 7, 22)
    end = manual_window.extend(now)
    assert end == now + timedelta(minutes=config.MANUAL_RUN_MINUTES)
    assert manual_window.is_open(now + timedelta(minutes=config.MANUAL_RUN_MINUTES - 1)) is True
    assert manual_window.is_open(end) is False
    assert manual_window.extend(now - timedelta(hours=1)) == end  # earlier request: unchanged
    assert manual_window.until() == end
    later = manual_window.extend(now + timedelta(minutes=30))
    assert later == now + timedelta(minutes=30 + config.MANUAL_RUN_MINUTES)
    assert manual_window.path() == os.path.join(config.STATE_DIR, "manual-until")


def test_manual_window_unreadable_file_reads_as_closed(state):
    os.makedirs(config.STATE_DIR)
    pathlib.Path(manual_window.path()).write_text("garbage")
    assert manual_window.until() is None


# === run supervision =========================================================


def _seed_running(rid="r1", pr=5):
    events.append("request_seen", "acme/app", pr, request_id=rid, ts=T0)
    events.append("review_started", "acme/app", pr, request_id=rid, ts=T0)


def _write_run(rid, pid, started_epoch):
    d = pathlib.Path(watcher.run_dir(rid))
    d.mkdir(parents=True, exist_ok=True)
    (d / "run.json").write_text(json.dumps({"pid": pid, "started_epoch": started_epoch}))


def _dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_safe_id_replaces_unsafe_characters_and_strips_leading_dots():
    assert watcher.safe_id("a b/c") == "a_b_c"
    assert watcher.safe_id("..hidden") == "hidden"
    assert watcher.safe_id("...") == "_"
    assert watcher.safe_id("") == "_"
    assert watcher.safe_id("OK-1._x") == "OK-1._x"


def test_run_and_worktree_dirs_live_under_runs_dir(state):
    assert watcher.run_dir("a/b") == os.path.join(config.RUNS_DIR, "a_b")
    assert watcher.worktree_dir("a/b") == os.path.join(config.RUNS_DIR, "a_b", "wt")


def test_read_run_returns_none_for_missing_or_garbled(state):
    assert watcher.read_run("r1") is None
    os.makedirs(watcher.run_dir("r1"))
    pathlib.Path(watcher.run_dir("r1"), "run.json").write_text("{nope")
    assert watcher.read_run("r1") is None
    _write_run("r1", 42, 1.5)
    assert watcher.read_run("r1") == {"pid": 42, "started_epoch": 1.5}


def test_pid_alive_for_self_and_for_a_reaped_child():
    assert watcher.pid_alive(os.getpid()) is True
    assert watcher.pid_alive(_dead_pid()) is False


def test_pid_alive_reaps_a_zombie_child_and_reports_dead():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    deadline = time.time() + 5
    while time.time() < deadline:
        time.sleep(0.1)
        if not watcher.pid_alive(p.pid):
            break
    assert watcher.pid_alive(p.pid) is False


def test_kill_group_terminates_the_whole_process_group():
    child = subprocess.Popen(["bash", "-c", "sleep 60 & wait"], start_new_session=True)
    time.sleep(0.3)
    assert watcher.pid_alive(child.pid) is True
    watcher.kill_group(child.pid)
    assert watcher.pid_alive(child.pid) is False
    with pytest.raises(ProcessLookupError):
        os.killpg(child.pid, 0)


def test_kill_group_on_a_missing_group_is_a_noop():
    watcher.kill_group(_dead_pid())


def test_timeout_seconds_default_and_env_override(monkeypatch):
    monkeypatch.delenv("REVIEW_WATCHER_TIMEOUT_SECONDS", raising=False)
    assert watcher.timeout_seconds() == config.REVIEW_TIMEOUT_MINUTES * 60
    monkeypatch.setenv("REVIEW_WATCHER_TIMEOUT_SECONDS", "2.5")
    assert watcher.timeout_seconds() == 2.5


def test_now_uses_override_else_the_clock(monkeypatch):
    monkeypatch.setenv("REVIEW_WATCHER_NOW", T0)
    assert watcher.now() == events.parse_ts(T0)
    monkeypatch.delenv("REVIEW_WATCHER_NOW")
    assert abs((watcher.now() - datetime.now(timezone.utc)).total_seconds()) < 5


def test_supervise_leaves_a_live_run_within_the_limit_alone(state):
    _seed_running()
    _write_run("r1", os.getpid(), time.time())
    changes = []
    assert watcher.supervise({"r1": True}, False, changes) == set()
    assert changes == []
    assert [e["type"] for e in events.read()] == ["request_seen", "review_started"]


def test_supervise_kills_and_fails_a_run_past_the_timeout(state, monkeypatch):
    _seed_running()
    child = subprocess.Popen(["sleep", "60"], start_new_session=True)
    _write_run("r1", child.pid, time.time() - 10_000)
    monkeypatch.setenv("REVIEW_WATCHER_TIMEOUT_SECONDS", "5")
    changes = []
    freed = watcher.supervise({"r1": True}, False, changes)
    child.wait(timeout=10)
    assert freed == {"r1"}
    assert changes == [{"kind": "failed", "repo": "acme/app", "pr": 5, "request_id": "r1",
                        "reason": "timeout"}]
    # the timeout event: reason kept, plus the timeout marker and limit (no step/finished)
    failed = [e for e in events.read() if e["type"] == "failed"][-1]
    assert failed["data"]["reason"] == "timeout" and failed["data"]["timeout"] is True
    assert "step" not in failed["data"] and "finished" not in failed["data"]
    # and one retry is queued as a fresh request
    assert events.read()[-1]["request_id"] == "r1-retry1"


def test_supervise_fails_a_dead_run_without_a_terminal_event(state):
    _seed_running()
    _write_run("r1", _dead_pid(), time.time())
    changes = []
    assert watcher.supervise({"r1": False}, False, changes) == {"r1"}
    assert events.read()[-1]["data"] == {"reason": "worker exited without a result"}
    assert changes[0]["reason"] == "worker exited without a result"


def test_supervise_dry_run_logs_but_changes_nothing(state, capsys, monkeypatch):
    _seed_running()
    _write_run("r1", _dead_pid(), time.time())
    assert watcher.supervise({"r1": False}, True, []) == set()
    assert "would fail dead run acme/app#5 r1" in capsys.readouterr().out
    _write_run("r1", os.getpid(), time.time() - 10_000)
    monkeypatch.setenv("REVIEW_WATCHER_TIMEOUT_SECONDS", "5")
    assert watcher.supervise({"r1": True}, True, []) == set()
    assert "would time out acme/app#5 r1" in capsys.readouterr().out
    assert events.read()[-1]["type"] == "review_started"


def test_supervise_skips_requests_that_are_not_running_or_have_no_run_file(state):
    events.append("request_seen", "acme/app", 5, request_id="queued1", ts=T0)
    _write_run("queued1", _dead_pid(), time.time())
    _seed_running("nofile", pr=6)
    assert watcher.supervise({"queued1": False, "nofile": False}, False, []) == set()
    assert events.read()[-1]["type"] == "review_started"


# === worker launch ===========================================================

# Output first: the test polls FAKE_LAUNCH_REC, then reads runner.log.
LAUNCH_STUB = """#!/bin/bash
echo "stub output"
{ pwd; printf '%s\\n' "$@"; } > "$FAKE_LAUNCH_REC"
ps -o pgid= -p $$ | tr -d ' ' >> "$FAKE_LAUNCH_REC"
"""


def _entry(pr=5, rid="r1"):
    return {"repo": "acme/app", "pr": pr, "request_id": rid}


def test_launch_starts_the_worker_detached_in_the_worktree(state, tmp_path, monkeypatch):
    wt = tmp_path / "wt"
    wt.mkdir()
    rec = tmp_path / "launch.rec"
    monkeypatch.setenv("FAKE_LAUNCH_REC", str(rec))
    monkeypatch.setattr(watcher, "RUN_REVIEW", str(executable(tmp_path / "run-review.sh", LAUNCH_STUB)))
    monkeypatch.setattr(watcher, "prepare_worktree", lambda entry: (str(wt), None))
    os.makedirs(watcher.run_dir("r1"))
    changes = []
    assert watcher.launch(_entry(), changes) is True
    run = watcher.read_run("r1")
    deadline = time.time() + 10
    while time.time() < deadline and not (rec.exists() and rec.read_text().strip().endswith(str(run["pid"]))):
        time.sleep(0.1)
    lines = rec.read_text().split("\n")
    assert os.path.realpath(lines[0]) == os.path.realpath(wt)
    assert lines[1:9] == ["--repo", "acme/app", "--pr", "5", "--run-dir", watcher.run_dir("r1"),
                          "--request-id", "r1"]
    assert lines[9] == str(run["pid"])  # session leader: pid == process group id
    assert abs(run["started_epoch"] - time.time()) < 30
    assert (pathlib.Path(watcher.run_dir("r1")) / "runner.log").read_text() == "stub output\n"
    assert changes == [{"kind": "started", "repo": "acme/app", "pr": 5, "request_id": "r1"}]


def test_launch_records_a_failed_event_when_the_worktree_cannot_be_prepared(state, monkeypatch):
    events.append("request_seen", "acme/app", 5, request_id="r1", ts=T0)
    monkeypatch.setattr(watcher, "prepare_worktree", lambda entry: (None, "no local checkout for acme/app"))
    changes = []
    assert watcher.launch(_entry(), changes) is False
    assert watcher.read_run("r1") is None
    last = events.read()[-1]
    assert last["type"] == "failed" and last["data"] == {"reason": "no local checkout for acme/app"}
    assert changes == [{"kind": "failed", "repo": "acme/app", "pr": 5, "request_id": "r1",
                        "reason": "no local checkout for acme/app"}]


def test_prepare_worktree_fails_for_a_repo_without_a_checkout(state, monkeypatch):
    monkeypatch.setattr(config, "REPO_CHECKOUTS", {})
    assert watcher.prepare_worktree(_entry()) == (None, "no local checkout for acme/app")


# === queue view ==============================================================


def test_fmt_wait():
    assert [queue_view.fmt_wait(m) for m in (0, 5, 59, 60, 61, 125)] == [
        "0m", "5m", "59m", "1h00m", "1h01m", "2h05m"]


def _row(pr, state_, requested, wait, title=None, repo="acme/app", author=None):
    e = {"repo": repo, "pr": pr, "state": state_, "requested_at": requested,
         "wait_office_minutes": wait}
    if author:
        e["author"] = author
    if title:
        e["title"] = title
    return e


def test_render_empty_queue():
    assert queue_view.render([]) == "\n".join([
        "🦉 Review Queue", "", queue_view.CHECKS, "",
        "#  AUTHOR  PR  STATE  WAITED  TITLE", "─" * 35, "(queue empty)", "", "", queue_view.HELP])
    assert queue_view.CHECKS == ("The watcher checks for review requests every 5 minutes "
                                     "during office hours.")
    assert queue_view.HELP == ("Shortcuts: Enter (oldest ready), 1-9 (ready row by number), "
                               "x1-x9 (dismiss that row), ? (help).")


def test_render_lists_shown_states_oldest_first_and_hides_terminal():
    rows = [_row(2, "running", "2026-11-04T11:00:00-08:00", 5, "second", author="bo"),
            _row(1, "queued", "2026-11-04T09:30:00-08:00", 125, author="ana-long"),
            _row(3, "posted", "2026-11-04T08:00:00-08:00", 1),
            _row(4, "failed", "2026-11-04T08:00:00-08:00", 1)]
    text = queue_view.render(rows)
    lines = text.splitlines()
    assert lines[:8] == ["🦉 Review Queue", "", queue_view.CHECKS, "",
                         "#  AUTHOR     PR   STATE    WAITED  TITLE",
                         "─" * len("   @bo        # 2  running  5m      second"),
                         "   @ana-long  # 1  queued   2h05m",
                         "   @bo        # 2  running  5m      second"]
    assert "# 3" not in text and "# 4" not in text
    assert lines[8:] == ["", "", queue_view.HINT_WAIT, "", queue_view.HELP]


def test_render_ready_rows_switch_to_the_open_hint_and_message_is_appended():
    text = queue_view.render([_row(1, "reminded", T0, 70, "t")], "done it\n")
    assert "1          # 1  reminded  1h10m   t" in text  # no author recorded: blank column
    assert queue_view.HINT_READY in text and queue_view.HINT_WAIT not in text
    assert text.endswith("\n\ndone it")


def test_render_numbers_only_ready_rows_oldest_first():
    rows = [_row(3, "ready", "2026-11-04T10:00:00-08:00", 5, author="cy"),
            _row(2, "queued", "2026-11-04T09:30:00-08:00", 30, author="bo"),
            _row(1, "reminded", "2026-11-04T09:00:00-08:00", 60, author="ana")]
    lines = queue_view.render(rows).splitlines()
    assert lines[6:9] == ["1  @ana    # 1  reminded  1h00m",
                          "   @bo     # 2  queued    30m",
                          "2  @cy     # 3  ready     5m"]


def test_render_empty_queue_keeps_the_header():
    lines = queue_view.render([]).splitlines()
    assert lines[4].startswith("#  AUTHOR") and lines[6] == "(queue empty)"


@pytest.mark.parametrize("typed,expected", [
    ("\n", "review-open 1"), ("1\n", "review-open 1"), ("2\n", "review-open 3"),
    ("review-rerun 7\n", "review-rerun 7\n"), ("12\n", "12\n"), ("0\n", "0\n"),
    ("3\n", None)])
def test_shortcut_maps_enter_and_pick_numbers_to_ready_rows(typed, expected):
    rows = [_row(3, "ready", "2026-11-04T10:00:00-08:00", 5),
            _row(2, "queued", "2026-11-04T09:30:00-08:00", 30),
            _row(1, "reminded", "2026-11-04T09:00:00-08:00", 60)]
    assert queue_view.shortcut(typed, rows) == expected


def test_enter_with_nothing_ready_says_so(monkeypatch):
    monkeypatch.setattr(queue_view.subprocess, "run", lambda *a, **k: pytest.fail("ran reviews.sh"))
    assert queue_view.run_command("\n", []) == "No reviews ready yet."
    assert queue_view.run_command("4\n", []) == "4: no ready review with that number."


def test_view_copy_does_not_mention_the_refresh_interval():
    # the pane redraws itself; the interval is noise to the reader
    for text in (queue_view.CHECKS, queue_view.HINT_WAIT, queue_view.HELP):
        assert "refresh" not in text.lower()


@pytest.mark.parametrize("line,expected", [
    ("review-open", ["open"]), ("review-open 12", ["open", "12"]), ("review-open #12", ["open", "12"]),
    ("review-restore 3", ["restore", "3"]), ("review-rerun #3", ["rerun", "3"]),
    ("review-restore", None), ("review-rerun", None), ("review-open abc", None),
    ("review-open 1 2", None), ("review-help", ["help"]), ("help", ["help"]),
    ("h", ["help"]), ("?", ["help"]), ("help 3", None), ("rm -rf /", None), ("", None),
    ("reviews", None),
])
def test_parse_typed_lines(line, expected):
    assert queue_view.parse(line) == expected


def test_run_command_refuses_unknown_lines_and_clears_on_empty():
    assert queue_view.run_command("   ") == ""
    out = queue_view.run_command("rm -rf /")
    assert out == f"rm -rf /: {queue_view.REFUSED}"


def test_run_command_runs_reviews_sh_with_pane_env(tmp_path, monkeypatch):
    rec = tmp_path / "rec"
    monkeypatch.setenv("FAKE_REC", str(rec))
    stub = executable(tmp_path / "reviews.sh",
                      '#!/bin/bash\necho "args=$* pane=$REVIEW_WATCHER_PANE" > "$FAKE_REC"\necho shown\necho oops >&2\n')
    monkeypatch.setattr(queue_view, "REVIEWS_SH", str(stub))
    assert queue_view.run_command("review-open #9") == "shown\noops"
    assert rec.read_text().strip() == "args=open 9 pane=1"


def test_run_command_without_output_says_done_and_survives_oserror(tmp_path, monkeypatch):
    monkeypatch.setattr(queue_view, "REVIEWS_SH", str(executable(tmp_path / "r.sh", "#!/bin/bash\nexit 0\n")))
    assert queue_view.run_command("review-help") == "review-help: done"

    def boom(*a, **k):
        raise OSError("nope")
    monkeypatch.setattr(queue_view.subprocess, "run", boom)
    assert queue_view.run_command("review-help") == "review-help: failed (nope)"


def test_refresh_without_clear_prints_and_updates_pill_and_workspace(state, monkeypatch, capsys):
    events.append("request_seen", "acme/app", 5, request_id="r1", ts=T0, data={"title": "T"})
    calls = []
    monkeypatch.setattr(queue_view.alerts, "update_pill", lambda entries: calls.append(("pill", len(entries))))
    monkeypatch.setattr(queue_view.workspace, "ensure",
                        lambda create=True: calls.append(("ws", create)))
    text = queue_view.refresh(False)
    out = capsys.readouterr().out
    assert out == text + "\n"
    assert "# 5  queued" in text and "AUTHOR" in text and text.endswith(queue_view.HELP)
    assert calls == [("pill", 1), ("ws", False)]  # the view never creates the workspace


def test_refresh_with_clear_redraws_only_when_the_text_changed(state, monkeypatch, capsys):
    monkeypatch.setattr(queue_view.alerts, "update_pill", lambda entries: None)
    monkeypatch.setattr(queue_view.workspace, "ensure", lambda: None)
    first = queue_view.refresh(True)
    out = capsys.readouterr().out
    assert out == "\033[H\033[2J" + first + "\n\n> "
    assert queue_view.refresh(True, last=first) == first
    assert capsys.readouterr().out == ""
    assert queue_view.refresh(True, "msg", last=first).endswith("msg")
    assert "msg" in capsys.readouterr().out


def test_refresh_survives_pill_and_workspace_failures(state, monkeypatch):
    def boom(*a):
        raise RuntimeError("socket")
    monkeypatch.setattr(queue_view.alerts, "update_pill", boom)
    monkeypatch.setattr(queue_view.workspace, "ensure", boom)
    assert queue_view.refresh(False).startswith("🦉 Review Queue")


def test_once_renders_to_stdout_and_exits_zero(tmp_path):
    env = dict(os.environ, REVIEW_WATCHER_HOME=str(tmp_path), REVIEW_WATCHER_CMUX="/usr/bin/false")
    p = subprocess.run(["bash", str(WATCHER_DIR / "queue-view.sh"), "--once"],
                       capture_output=True, text=True, env=env, timeout=30)
    assert p.returncode == 0
    assert p.stdout.startswith(f"🦉 Review Queue\n\n{queue_view.CHECKS}\n\n#  AUTHOR")
    assert "\n(queue empty)\n" in p.stdout
    assert "\033" not in p.stdout


def test_input_reads_a_line_then_times_out_then_sleeps_after_eof(monkeypatch):
    r, w = os.pipe()
    stream = os.fdopen(r)
    typed = queue_view.Input(stream)
    assert typed.read(0.05) is None
    os.write(w, b"hello\n")
    assert typed.read(1) == "hello\n"
    os.close(w)
    slept = []
    monkeypatch.setattr(queue_view.time, "sleep", lambda s: slept.append(s))
    assert typed.read(0.5) is None and typed.open is False
    assert typed.read(0.5) is None
    assert slept == [0.5, 0.5]
    stream.close()


class _StopLoop(Exception):
    pass


def test_main_loop_runs_banner_click_requests_as_review_open(state, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(queue_view.alerts, "update_pill", lambda entries: None)
    monkeypatch.setattr(queue_view.workspace, "ensure", lambda: None)
    rec = tmp_path / "rec"
    monkeypatch.setenv("FAKE_REC", str(rec))
    monkeypatch.setattr(queue_view, "REVIEWS_SH", str(executable(
        tmp_path / "reviews.sh", '#!/bin/bash\necho "args=$*" >> "$FAKE_REC"\necho "ran $*"\n')))
    # time.sleep is patched process-wide, and a real `ps` call can sleep inside subprocess
    # on Python 3.12, so skip that call and count only the loop's own poll sleeps.
    monkeypatch.setattr(queue_view.view_restart, "write", lambda path, pid=None: True)
    open_requests.add(12)
    sleeps = []
    real_sleep = time.sleep

    def fake_sleep(seconds):
        # queue_view.time is the global module: subprocess polls through the same sleep.
        if seconds != queue_view.POLL_SECONDS:
            return real_sleep(seconds)
        sleeps.append(seconds)
        if len(sleeps) >= 2:
            raise _StopLoop

    monkeypatch.setattr(queue_view.time, "sleep", fake_sleep)
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    with pytest.raises(_StopLoop):
        queue_view.main([])
    assert rec.read_text().strip() == "args=open 12"
    out = capsys.readouterr().out
    assert out.count("\033[H\033[2J") == 2  # first draw, then redraw with the command output
    assert out.endswith("ran open 12\n\n> ")


def test_render_flags_rereviews_in_the_title_cell():
    text = queue_view.render([_row(1, "ready", T0, 5, "again") | {"rereview": True},
                              _row(2, "ready", T0, 5, "fresh")])
    assert "[re-review] again" in text
    assert "[re-review] fresh" not in text
