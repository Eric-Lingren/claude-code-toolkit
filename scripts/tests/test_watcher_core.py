"""Tests for the shared watcher core (scripts/watcher-core/).

The core must carry no review-specific names or imports and must be driven entirely
by its parameters (watcher name, state dir, label, worker env flag, event vocabulary),
so a second watcher can reuse it. Each test here stands up a made-up second watcher,
"pr-revise-watcher", with a vocabulary and hours of its own.
"""

import ast
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import sysconfig
import time
from datetime import datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

import pytest

def _is_stdlib_module(name):
    """True when name is a standard library module.

    sys.stdlib_module_names exists from Python 3.10. Older interpreters fall back to
    checking that the module lives under the stdlib directory (or is built in).
    """
    names = getattr(sys, "stdlib_module_names", None)
    if names is not None:
        return name in names
    if name in sys.builtin_module_names:
        return True
    import importlib.util

    spec = importlib.util.find_spec(name)
    origin = getattr(spec, "origin", None)
    if spec is None or origin in (None, "built-in", "frozen"):
        return spec is not None
    stdlib_dir = pathlib.Path(sysconfig.get_paths()["stdlib"]).resolve()
    return stdlib_dir in pathlib.Path(origin).resolve().parents and "site-packages" not in origin


CORE = pathlib.Path(__file__).resolve().parents[1] / "watcher-core"
sys.path.insert(0, str(CORE))

import active_hours  # noqa: E402
import alert_kit  # noqa: E402
import event_log  # noqa: E402
import run_supervision  # noqa: E402
import worker_launch  # noqa: E402
from watcher_identity import WatcherIdentity  # noqa: E402

NY = ZoneInfo("America/New_York")
IDENTITY = WatcherIdentity(name="pr-revise-watcher", label="local.pr-revise-watcher",
                           worker_env_flag="REVISE_WORKER")


def executable(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


# --- the core stays agnostic ---------------------------------------------------


def core_sources():
    return sorted(p for p in CORE.iterdir() if p.is_file() and p.suffix in (".py", ".sh"))


def test_core_has_no_review_specific_names():
    for path in core_sources():
        assert not re.search(r"review", path.read_text(), re.I), f"{path.name} names review"


def test_core_imports_nothing_from_a_concrete_watcher():
    own = {p.stem for p in CORE.glob("*.py")}
    forbidden = {"config", "events", "alerts", "watcher", "office_minutes", "manual_window",
                 "queue_view", "workspace", "reviews", "poll", "report"}
    for path in CORE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module.split(".")[0]]
            for n in names:
                assert n not in forbidden, f"{path.name} imports {n}"
                assert n in own or _is_stdlib_module(n), f"{path.name} imports {n}"


def test_core_names_no_concrete_state_paths_or_zones():
    for path in core_sources():
        text = path.read_text()
        for literal in ("America/Los_Angeles", "events.jsonl", "state.json", "REVIEW_WATCHER"):
            assert literal not in text, f"{path.name} restates {literal!r}"


# --- identity -------------------------------------------------------------------


def test_identity_derives_prefix_state_dir_and_label(monkeypatch):
    assert IDENTITY.env_prefix == "PR_REVISE_WATCHER"
    assert IDENTITY.env_var("HOME") == "PR_REVISE_WATCHER_HOME"
    monkeypatch.delenv("PR_REVISE_WATCHER_HOME", raising=False)
    monkeypatch.delenv("PR_REVISE_WATCHER_LABEL", raising=False)
    assert IDENTITY.state_dir() == os.path.expanduser("~/.local/state/pr-revise-watcher")
    assert IDENTITY.resolved_label() == "local.pr-revise-watcher"
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", "/x/home")
    monkeypatch.setenv("PR_REVISE_WATCHER_LABEL", "local.test")
    assert IDENTITY.state_dir() == "/x/home" and IDENTITY.resolved_label() == "local.test"
    assert IDENTITY.env("MISSING", "dflt") == "dflt"


def test_identity_state_dir_default_can_be_overridden_by_the_watcher():
    other = WatcherIdentity(name="x-watcher", label="l", worker_env_flag="F", state_dir_default="~/s/x")
    assert other.state_dir() == os.path.expanduser("~/s/x")


# --- event log ------------------------------------------------------------------

SPEC = event_log.EventSpec(
    event_types=("request_seen", "revise_started", "revise_done", "gave_up", "denied"),
    states=("queued", "running", "done", "abandoned"),
    terminal=("done", "abandoned"),
    transitions={"request_seen": "queued", "revise_started": "running",
                 "revise_done": "done", "gave_up": "abandoned"},
    timestamp_fields={"revise_started": "began", "revise_done": "finished", "gave_up": "gave_up_at"},
    counters={"denied": "denials"}, reasons={"gave_up": "why"},
)
T0 = "2026-11-04T10:00:00-08:00"


def make_log(tmp_path):
    return event_log.EventLog(str(tmp_path / "state" / "log.jsonl"), SPEC,
                              lambda a, b: int((b - a).total_seconds() // 60))


def test_event_log_uses_its_own_vocabulary(tmp_path):
    log = make_log(tmp_path)
    with pytest.raises(ValueError, match="unknown event type"):
        log.append("review_started", "o/r", 1, request_id="r1")
    ev, created = log.append("request_seen", "o/r", 1, request_id="r1", ts=T0)
    assert created and log.read() == [ev]
    assert log.append("request_seen", "o/r", 1, request_id="r1")[1] is False
    log.append("revise_started", "o/r", 1, ts="2026-11-04T10:10:00-08:00")  # attaches to r1
    log.append("denied", "o/r", 1)
    log.append("denied", "o/r", 1)
    log.append("gave_up", "o/r", 1, ts="2026-11-04T10:30:00-08:00", data={"reason": "flaky"})
    log.append("revise_done", "o/r", 1, ts="2026-11-04T10:40:00-08:00")  # terminal is sticky
    (e,) = log.reduce(log.read(), event_log.parse_ts("2026-11-04T12:00:00-08:00"))
    assert (e["state"], e["denials"], e["why"]) == ("abandoned", 2, "flaky")
    assert e["began"] == "2026-11-04T10:10:00-08:00" and "finished" not in e
    assert e["wait_office_minutes"] == 30  # frozen at the terminal event, by this watcher's clock
    assert "denied_tool_calls" not in e and "failed_reason" not in e


def test_event_log_append_parses_only_request_lines_and_skips_scan_with_request_id(tmp_path, monkeypatch):
    log = make_log(tmp_path)
    log.append("request_seen", "o/r", 1, request_id="r1", ts=T0)
    log.append("request_seen", "o/r", 1, request_id="r2", ts=T0)
    for _ in range(20):
        log.append("denied", "o/r", 1, request_id="r1")
    parsed = []
    real = event_log.json.loads
    monkeypatch.setattr(event_log.json, "loads", lambda l: parsed.append(l) or real(l))
    ev, _ = log.append("denied", "o/r", 1)  # no request_id: latest request wins
    assert ev["request_id"] == "r2"
    assert len(parsed) == 2 and all("request_seen" in l for l in parsed)
    parsed.clear()
    log.append("denied", "o/r", 1, request_id="r1")
    assert parsed == []  # request_id given: the log is not read
    assert log.append("request_seen", "o/r", 1, request_id="r1")[1] is False


def test_event_log_request_event_name_is_parameterized(tmp_path):
    spec = event_log.EventSpec(
        event_types=("opened", "closed"), states=("open", "shut"), terminal=("shut",),
        transitions={"closed": "shut"}, timestamp_fields={"closed": "closed_at"},
        request_event="opened", initial_state="open")
    log = event_log.EventLog(str(tmp_path / "l.jsonl"), spec, lambda a, b: 0)
    log.append("opened", "o/r", 2, request_id="a", ts=T0)
    log.append("closed", "o/r", 2, ts=T0)
    (e,) = log.reduce(log.read())
    assert e["state"] == "shut" and e["closed_at"] == T0


def test_event_log_cli_runs_over_any_log(tmp_path, capsys):
    log = make_log(tmp_path)
    state_path = str(tmp_path / "state" / "snap.json")
    run = lambda *a: event_log.run_cli(list(a), log, state_path, "Other watcher", "other.py")  # noqa: E731
    assert run("append", "request_seen", "--repo", "o/r", "--pr", "3", "--request-id", "r9") == 0
    assert capsys.readouterr().out.strip() == "r9"
    assert run("append", "revise_started", "--repo", "o/r", "--pr", "9") == 1
    assert "other.py: no request for o/r#9" in capsys.readouterr().err
    assert run("state", "--json", "--write") == 0
    assert json.loads(capsys.readouterr().out)[0]["state"] == "queued"
    assert json.loads(pathlib.Path(state_path).read_text())[0]["request_id"] == "r9"
    assert run("log-path") == 0 and capsys.readouterr().out.strip() == log.path
    with pytest.raises(SystemExit):  # the type choices come from the spec
        run("append", "review_started", "--repo", "o/r", "--pr", "3")


# --- active hours -----------------------------------------------------------------


def ny(d, hh, mm=0):
    return datetime(2026, 11, d, hh, mm, tzinfo=NY)


SCHEDULE = active_hours.Schedule(
    tz=NY, weekdays=(0, 1, 2, 3, 4), office_start=dtime(8, 0), office_end=dtime(12, 0),
    active_start=dtime(7, 30), active_end=dtime(13, 0))


def test_schedule_uses_its_own_zone_hours_and_window():
    assert SCHEDULE.office_minutes(ny(4, 6), ny(4, 20)) == 240  # Wed, 8-12 only
    assert SCHEDULE.office_minutes(ny(7, 6), ny(8, 20)) == 0    # Sat-Sun
    assert SCHEDULE.office_minutes(ny(4, 12), ny(4, 8)) == 0
    assert SCHEDULE.in_active_window(ny(4, 7, 30)) and SCHEDULE.in_active_window(ny(4, 12, 59))
    assert not SCHEDULE.in_active_window(ny(4, 7, 29)) and not SCHEDULE.in_active_window(ny(4, 13))
    assert not SCHEDULE.in_active_window(ny(7, 9))
    # 10:00 New York is 07:00 Los Angeles: the schedule's zone decides, not the caller's
    assert SCHEDULE.in_active_window(ny(4, 10).astimezone(ZoneInfo("America/Los_Angeles")))


def test_manual_window_is_keyed_by_the_state_dir_it_is_given(tmp_path):
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    now = ny(7, 22)
    end = active_hours.manual_extend(a, now, 45)
    assert end == now + timedelta(minutes=45)
    assert active_hours.manual_is_open(a, now + timedelta(minutes=44))
    assert not active_hours.manual_is_open(a, end)
    assert not active_hours.manual_is_open(b, now) and active_hours.manual_until(b) is None
    assert active_hours.manual_extend(a, now - timedelta(hours=1), 45) == end
    assert active_hours.manual_path(a) == os.path.join(a, "manual-until")


# --- alert kit --------------------------------------------------------------------

ALERT = alert_kit.AlertSpec(
    env_prefix=IDENTITY.env_prefix, workspace_title="Revise Watcher", group="revisions",
    pill_key="revise", pill_icon="pencil", pill_color="#FF0000", ready_states=("done",),
    notify_default="/nope/notify.sh", banner_actions="/nope/actions.py",
    legacy_workspace_titles=("Old Title",), cmux_timeout=2)


@pytest.fixture
def cmux_log(tmp_path, monkeypatch):
    log = tmp_path / "cmux.log"
    log.write_text("")
    stub = executable(tmp_path / "cmux", '#!/bin/bash\necho "$*" >> "$FAKE_LOG"\n'
                      '[ "$1" = list-workspaces ] && echo "  workspace:8  Old Title"\nexit 0\n')
    monkeypatch.setenv("PR_REVISE_WATCHER_CMUX", str(stub))
    monkeypatch.setenv("FAKE_LOG", str(log))
    return log


def test_alert_kit_reads_hooks_under_the_watchers_prefix(cmux_log, monkeypatch):
    monkeypatch.setenv("REVIEW_WATCHER_CMUX", "/should/be/ignored")
    assert alert_kit.cmux_bin(ALERT) == os.environ["PR_REVISE_WATCHER_CMUX"]
    monkeypatch.setenv("PR_REVISE_WATCHER_ALERTER", "")
    assert alert_kit.alerter_bin(ALERT) is None
    monkeypatch.setenv("PR_REVISE_WATCHER_NOTIFY", "/x/n")
    assert alert_kit.notify_bin(ALERT) == "/x/n"
    monkeypatch.delenv("PR_REVISE_WATCHER_NOTIFY")
    assert alert_kit.notify_bin(ALERT) == "/nope/notify.sh"


def test_alert_kit_finds_legacy_workspace_and_sets_its_own_pill(cmux_log):
    assert alert_kit.find_workspace(ALERT) == "workspace:8"
    assert alert_kit.update_pill(ALERT, [{"state": "done"}, {"state": "queued"}]) == 1
    assert cmux_log.read_text().splitlines()[-1] == (
        "set-status revise 1 ready --icon pencil --color #FF0000 --workspace workspace:8")
    assert alert_kit.update_pill(ALERT, [{"state": "queued"}], "workspace:8") == 0
    assert cmux_log.read_text().splitlines()[-1] == "clear-status revise --workspace workspace:8"


def test_alert_kit_set_pill_count_labels_the_count_and_clears_at_zero(cmux_log):
    assert alert_kit.set_pill_count(ALERT, 3, "running") == 3
    assert cmux_log.read_text().splitlines()[-1] == (
        "set-status revise 3 running --icon pencil --color #FF0000 --workspace workspace:8")
    assert alert_kit.set_pill_count(ALERT, 0, "running") == 0
    assert cmux_log.read_text().splitlines()[-1] == "clear-status revise --workspace workspace:8"


def test_alert_kit_plain_banner_uses_its_group_and_notify(tmp_path, monkeypatch):
    log = tmp_path / "n.log"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("PR_REVISE_WATCHER_NOTIFY",
                       str(executable(tmp_path / "notify", '#!/bin/bash\nprintf "%s|" "$@" >> "$FAKE_LOG"\n')))
    monkeypatch.setenv("PR_REVISE_WATCHER_CMUX", "/x/cmux")
    monkeypatch.setenv("PR_REVISE_WATCHER_ALERTER", "")
    alert_kit.banner(ALERT, "T", "M", "workspace:8", actionable=True)
    assert log.read_text().startswith("--title|T|--message|M|--group|revisions|--execute|")


def test_alert_kit_actionable_banner_runs_the_watchers_own_actions_script(monkeypatch):
    seen = {}
    monkeypatch.setenv("PR_REVISE_WATCHER_ALERTER", "/x/alerter")
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: seen.update(args=args, kw=kw))
    alert_kit.banner(ALERT, "T", "M", None, actionable=True, pr=4)
    assert seen["args"] == [sys.executable, "/nope/actions.py", "--title", "T", "--message", "M", "--pr", "4"]
    assert seen["kw"]["start_new_session"] is True


def test_dedup_state_lives_in_the_given_state_dir_with_given_kinds(tmp_path):
    d = str(tmp_path / "s")
    assert alert_kit.load_dedup(d, ("sent",)) == {"sent": []}
    alert_kit.save_dedup(d, {"sent": ["a"]})
    assert alert_kit.load_dedup(d, ("sent",)) == {"sent": ["a"]}
    assert alert_kit.dedup_path(d) == os.path.join(d, "alerts.json")


# --- run supervision and worker launch -------------------------------------------


def test_run_paths_and_files_follow_the_runs_dir_given(tmp_path):
    runs = str(tmp_path / "runs")
    assert run_supervision.run_dir(runs, "a/b") == os.path.join(runs, "a_b")
    assert run_supervision.worktree_dir(runs, "a/b") == os.path.join(runs, "a_b", "wt")
    assert run_supervision.read_run(runs, "a/b") is None
    os.makedirs(run_supervision.run_dir(runs, "a/b"))
    run_supervision.write_run(run_supervision.run_dir(runs, "a/b"), 42, 7.5)
    run = run_supervision.read_run(runs, "a/b")
    assert (run["pid"], run["started_epoch"]) == (42, 7.5)


def test_timeout_seconds_takes_the_override_string_or_minutes():
    assert run_supervision.timeout_seconds(None, 2) == 120
    assert run_supervision.timeout_seconds("", 2) == 120
    assert run_supervision.timeout_seconds("1.5", 2) == 1.5


def test_start_worker_and_supervise_a_second_watchers_run(tmp_path):
    runs = str(tmp_path / "runs")
    rdir = run_supervision.run_dir(runs, "q1")
    os.makedirs(rdir)
    wt = tmp_path / "wt"
    wt.mkdir()
    proc = worker_launch.start_worker(["bash", "-c", "pwd; sleep 60"], str(wt), rdir)
    try:
        run = run_supervision.read_run(runs, "q1")
        assert run["pid"] == proc.pid and os.getpgid(proc.pid) == proc.pid
        entries = [{"request_id": "q1", "repo": "o/r", "pr": 1, "state": "running"},
                   {"request_id": "q2", "repo": "o/r", "pr": 2, "state": "queued"}]
        failed, logs, changes = [], [], []
        # within the limit: untouched
        assert run_supervision.supervise(entries, {"q1": True}, False, changes, runs, 600,
                                         lambda e, r: failed.append((e["request_id"], r)), logs.append) == set()
        assert failed == [] and changes == []
        # past the limit: killed and failed through the watcher's own callback
        time.sleep(0.2)
        freed = run_supervision.supervise(entries, {"q1": True}, False, changes, runs, 0.05,
                                          lambda e, r: failed.append((e["request_id"], r)), logs.append)
        proc.wait(timeout=10)
        assert freed == {"q1"} and failed == [("q1", "timeout")]
        assert changes[0]["kind"] == "failed" and logs[-1] == "failed (timeout) o/r#1 q1"
        assert (pathlib.Path(rdir) / "runner.log").read_text().strip() == str(wt.resolve()) or \
            os.path.realpath((pathlib.Path(rdir) / "runner.log").read_text().strip()) == str(wt.resolve())
    finally:
        if proc.poll() is None:
            run_supervision.kill_group(proc.pid)


def test_supervise_honors_a_custom_running_state(tmp_path):
    runs = str(tmp_path / "runs")
    os.makedirs(run_supervision.run_dir(runs, "q1"))
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    run_supervision.write_run(run_supervision.run_dir(runs, "q1"), dead.pid)
    failed = []
    entry = {"request_id": "q1", "repo": "o/r", "pr": 1, "state": "working"}
    args = ([entry], {"q1": False}, False, [], runs, 60, lambda e, r: failed.append(r), lambda m: None)
    assert run_supervision.supervise(*args) == set()  # default "running" state: not matched
    assert run_supervision.supervise(*args, running_state="working") == {"q1"}
    assert failed == ["worker exited without a result"]


def test_supervise_tick_catches_dead_and_overdue_runs_for_any_watcher(tmp_path):
    runs = str(tmp_path / "runs")
    for rid in ("dead1", "slow1"):
        os.makedirs(run_supervision.run_dir(runs, rid))
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    run_supervision.write_run(run_supervision.run_dir(runs, "dead1"), gone.pid)
    slow = subprocess.Popen(["sleep", "60"], start_new_session=True)
    run_supervision.write_run(run_supervision.run_dir(runs, "slow1"), slow.pid,
                              started_epoch=time.time() - 3600)
    entries = [{"request_id": r, "repo": "o/r", "pr": i, "state": "working"}
               for i, r in enumerate(("dead1", "slow1"))]
    failed, changes = [], []
    try:
        alive, freed = run_supervision.supervise_tick(
            lambda: entries, False, changes, runs, 600,
            lambda e, r: failed.append((e["request_id"], r)), lambda m: None,
            running_state="working")
        slow.wait(timeout=10)
        assert alive == {"dead1": False, "slow1": True}
        assert freed == {"dead1", "slow1"}
        assert sorted(failed) == [("dead1", "worker exited without a result"),
                                  ("slow1", "timeout")]
    finally:
        if slow.poll() is None:
            run_supervision.kill_group(slow.pid)


# --- worker shell library ---------------------------------------------------------

MINI_WORKER = """#!/usr/bin/env bash
set -uo pipefail
LAUNCH_CWD="$(pwd)"
HERE="$(cd "$(dirname "$0")" && pwd)"
WORKER_PROG="mini.sh"; WORKER_NAME="mini"
WORKER_CONFIG="$HERE/fake_config.py"; WORKER_EVENTS="$HERE/fake_events.py"
WORKER_ALERTS="$HERE/fake_alerts.py"
WORKER_ENV_FLAG="REVISE_WORKER"; WORKER_TIMEOUT_KEY="REVISE_TIMEOUT_MINUTES"
WORKER_DENIED_EVENT="denied"
. "$CORE/worker-lib.sh"
worker_parse_args "$@"
worker_setup
worker_event revise_started
ALLOWED=("Read"); DENIED=("Bash(git push:*)")
worker_clear_outputs out.txt
worker_run_claude "do $PR"
worker_collect_result
[ "$RC" -ne 0 ] && worker_fail "claude exited $RC$HINT"
[ -z "$SESSION_ID" ] && worker_fail "no session$HINT"
worker_event revise_done
worker_run_alerts
echo "done: $RUN_DIR"
"""

FAKE_CONFIG = """import json, sys
v = {"CLAUDE_BIN": sys.argv[0].replace("fake_config.py", "claude"), "CLAUDE_CONFIG_DIR": "/cfg/other",
     "NODE_BIN_DIR": "/no/such/dir", "REVISE_TIMEOUT_MINUTES": 7}
print(json.dumps(v[sys.argv[2]]))
"""

FAKE_EVENTS = """import os, sys
open(os.environ["FAKE_EVENTS_LOG"], "a").write(" ".join(sys.argv[1:]) + "\\n")
"""

FAKE_ALERTS = """import os, sys
open(os.environ["FAKE_EVENTS_LOG"], "a").write("ALERTS " + " ".join(sys.argv[1:]) + "\\n")
"""

FAKE_CLAUDE = """#!/bin/bash
{ printf 'ARGS:'; printf ' [%s]' "$@"; echo; echo "REVISE_WORKER=${REVISE_WORKER:-}"; echo "REVIEW_WORKER=${REVIEW_WORKER:-}";
  echo "CLAUDE_CONFIG_DIR=$CLAUDE_CONFIG_DIR"; } > "$FAKE_REC"
case "$FAKE_MODE" in
  ok) echo '{"session_id":"s-1","permission_denials":[{"tool_name":"Bash","tool_input":{"command":"ls"}}]}' ;;
  crash) exit 4 ;;
esac
"""


@pytest.fixture
def mini(tmp_path, monkeypatch):
    executable(tmp_path / "mini.sh", MINI_WORKER)
    (tmp_path / "fake_config.py").write_text(FAKE_CONFIG)
    (tmp_path / "fake_events.py").write_text(FAKE_EVENTS)
    (tmp_path / "fake_alerts.py").write_text(FAKE_ALERTS)
    executable(tmp_path / "claude", FAKE_CLAUDE)
    monkeypatch.setenv("CORE", str(CORE))
    monkeypatch.setenv("FAKE_EVENTS_LOG", str(tmp_path / "events.log"))
    monkeypatch.setenv("FAKE_REC", str(tmp_path / "claude.rec"))
    monkeypatch.delenv("REVIEW_WORKER", raising=False)

    def run(mode, *extra):
        monkeypatch.setenv("FAKE_MODE", mode)
        return subprocess.run(["bash", str(tmp_path / "mini.sh"), "--repo", "o/r", "--pr", "5",
                               "--run-dir", str(tmp_path / "run"), *extra],
                              capture_output=True, text=True, cwd=tmp_path)
    return tmp_path, run


def test_worker_lib_exports_the_watchers_own_flag_and_config(mini):
    tmp, run = mini
    (tmp / "run").mkdir()
    (tmp / "run" / "out.txt").write_text("stale")
    p = run("ok", "--request-id", "q1")
    assert p.returncode == 0, p.stderr
    assert p.stdout.strip() == f"done: {(tmp / 'run').resolve()}"
    rec = (tmp / "claude.rec").read_text()
    assert "REVISE_WORKER=1" in rec and "REVIEW_WORKER=\n" in rec
    assert "CLAUDE_CONFIG_DIR=/cfg/other" in rec
    assert "[-p] [do 5]" in rec and "[--allowedTools] [Read] [--disallowedTools] [Bash(git push:*)]" in rec
    assert not (tmp / "run" / "out.txt").exists()
    assert (tmp / "run" / "session_id").read_text().strip() == "s-1"
    lines = (tmp / "events.log").read_text().splitlines()
    assert lines == [
        "append revise_started --repo o/r --pr 5 --request-id q1",
        "append denied --repo o/r --pr 5 --request-id q1 --tool Bash(ls)",
        "append revise_done --repo o/r --pr 5 --request-id q1",
        "ALERTS run",
    ]


def test_worker_lib_failure_uses_its_name_and_reports_the_reason(mini):
    tmp, run = mini
    p = run("crash")
    assert p.returncode == 1
    assert "mini: claude exited 4" in p.stderr
    lines = (tmp / "events.log").read_text().splitlines()
    assert lines[-2:] == ["append failed --repo o/r --pr 5 --reason claude exited 4", "ALERTS run"]


def test_worker_lib_usage_line_names_the_script(mini):
    tmp, run = mini
    p = subprocess.run(["bash", str(tmp / "mini.sh"), "--repo", "o/r"], capture_output=True, text=True)
    assert p.returncode == 2
    assert "usage: mini.sh --repo ORG/REPO --pr N --run-dir DIR [--request-id ID]" in p.stderr


def test_parse_claude_result_reads_session_and_denials(tmp_path):
    f = tmp_path / "r.json"
    f.write_text(json.dumps({"session_id": "S", "permission_denials": [
        {"tool_name": "Bash", "tool_input": {"command": "rm x"}},
        {"tool": "WebFetch", "tool_input": {"url": "u"}}, {}]}))
    out = subprocess.run([sys.executable, str(CORE / "parse-claude-result.py"), str(f)],
                         capture_output=True, text=True).stdout
    assert out.splitlines() == ["S", "Bash(rm x)", "WebFetch", "unknown"]
    for bad in ("not json", "[1]"):
        f.write_text(bad)
        out = subprocess.run([sys.executable, str(CORE / "parse-claude-result.py"), str(f)],
                             capture_output=True, text=True).stdout
        assert out == "\n"
    missing = subprocess.run([sys.executable, str(CORE / "parse-claude-result.py"), str(tmp_path / "none")],
                             capture_output=True, text=True)
    assert missing.returncode == 0 and missing.stdout == "\n"


# --- cli kit --------------------------------------------------------------------


def test_cli_kit_parser_errors_exit_2_in_both_styles(capsys):
    import cli_kit

    with pytest.raises(SystemExit) as exc:
        cli_kit.make_parser_class("x.py")(prog="x").parse_args(["--nope"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert err.startswith("usage:") and "x.py: error:" in err
    with pytest.raises(SystemExit) as exc:
        cli_kit.make_parser_class(usage_on_error=False)(prog="x").parse_args(["--nope"])
    assert exc.value.code == 2
    assert capsys.readouterr().err.startswith("error: ")


def test_load_dedup_treats_non_dict_json_and_non_list_values_as_empty(tmp_path):
    d = str(tmp_path)
    for payload in ("[1, 2]", '"x"', "null", "5"):
        with open(alert_kit.dedup_path(d), "w", encoding="utf-8") as fh:
            fh.write(payload)
        assert alert_kit.load_dedup(d, ("sent",)) == {"sent": []}
    with open(alert_kit.dedup_path(d), "w", encoding="utf-8") as fh:
        fh.write('{"sent": "abc", "other": 3}')
    assert alert_kit.load_dedup(d, ("sent", "other")) == {"sent": [], "other": []}


def test_dedup_keeps_only_the_newest_ids(tmp_path):
    d = str(tmp_path)
    ids = [f"r{i}" for i in range(alert_kit.DEDUP_MAX_IDS + 10)]
    alert_kit.save_dedup(d, {"sent": ids})
    assert alert_kit.load_dedup(d, ("sent",))["sent"] == ids[-alert_kit.DEDUP_MAX_IDS:]


# --- kill_group safety (pid reuse) --------------------------------------------

def _leader():
    return subprocess.Popen(["sleep", "60"], start_new_session=True)


def test_kill_group_refuses_pid_le_1(monkeypatch):
    calls = []
    monkeypatch.setattr(run_supervision.os, "killpg", lambda *a: calls.append(a))
    for pid in (0, 1, -1):
        run_supervision.kill_group(pid, run_supervision.process_start_time(1))
    assert calls == []


def test_kill_group_refuses_start_time_mismatch():
    proc = _leader()
    try:
        run_supervision.kill_group(proc.pid, "Mon Jan  1 00:00:00 1990")
        assert proc.poll() is None
    finally:
        proc.kill()
        proc.wait()


def test_kill_group_kills_on_start_time_match():
    proc = _leader()
    start = run_supervision.process_start_time(proc.pid)
    assert start
    run_supervision.kill_group(proc.pid, start)
    assert proc.wait(timeout=5) is not None


def test_kill_group_legacy_run_without_start_time_needs_group_leader():
    not_leader = subprocess.Popen(["sleep", "60"])  # shares our group
    try:
        run_supervision.kill_group(not_leader.pid)
        assert not_leader.poll() is None
    finally:
        not_leader.kill()
        not_leader.wait()
    leader = _leader()
    run_supervision.kill_group(leader.pid)
    assert leader.wait(timeout=5) is not None


def test_write_run_records_start_time(tmp_path):
    proc = _leader()
    try:
        run_supervision.write_run(str(tmp_path), proc.pid)
        run = json.load(open(os.path.join(str(tmp_path), "run.json")))
        assert run["start_time"] == run_supervision.process_start_time(proc.pid)
    finally:
        proc.kill()
        proc.wait()
