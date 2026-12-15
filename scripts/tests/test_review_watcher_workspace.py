"""Tests for the pinned Review Queue workspace and live queue view.

cmux is a fake python binary keeping a workspace list in a JSON file, so close,
recreate and reorder can be asserted. gh, terminal-notifier and claude are stubs.
The real cmux is never touched.
"""

import json
import os
import pathlib
import stat
import subprocess
import sys
import time

import pytest

WATCHER_DIR = pathlib.Path(__file__).resolve().parents[1] / "review-watcher"
WATCHER = WATCHER_DIR / "watcher.sh"
EVENTS = WATCHER_DIR / "events.py"
QUEUE_VIEW = WATCHER_DIR / "queue-view.sh"
REPO = "acme/app"
TITLE = "🦉 Review Queue"
SEEN = "2026-11-04T09:00:00-08:00"
TICK = "2026-11-04T09:40:00-08:00"

GH = """#!/bin/sh
case "$1 $2" in
  "api graphql") echo '{"data":{"viewer":{"login":"me"},"search":{"nodes":[]}}}' ;;
  "api user") echo me ;;
  "pr view") echo '{"reviews":[]}' ;;
esac
"""

FAKE_CMUX = r'''#!/usr/bin/env python3
import json, os, sys
db = os.environ["FAKE_CMUX_DB"]
a = sys.argv[1:]
with open(os.environ["FAKE_CMUX_LOG"], "a") as f:
    f.write(" ".join(a) + "\n")
if os.environ.get("FAKE_CMUX_MODE") == "fail":
    sys.exit(1)
if os.environ.get("FAKE_CMUX_MODE") == "send-fails" and a[:1] in (["send"], ["send-key"]):
    sys.exit(1)
st = json.load(open(db))
def save():
    json.dump(st, open(db, "w"))
def opt(name):
    return a[a.index(name) + 1] if name in a else None
cmd = a[0] if a else ""
if cmd == "list-workspaces":
    for w in st["ws"]:
        print(("* " if w["sel"] else "  ") + w["ref"] + "  " + w["title"])
elif cmd == "new-workspace":
    st["n"] += 1
    ref = "workspace:%d" % st["n"]
    st["ws"].append({"ref": ref, "title": "untitled", "sel": False, "pinned": False,
                     "command": opt("--command")})
    save(); print("OK " + ref)
elif cmd == "rename-workspace":
    for w in st["ws"]:
        if w["ref"] == opt("--workspace"):
            w["title"] = a[-1]
    save()
elif cmd == "reorder-workspace":
    w = next(w for w in st["ws"] if w["ref"] == opt("--workspace"))
    st["ws"].remove(w); st["ws"].insert(int(opt("--index")), w); save()
elif cmd == "workspace-action":
    for w in st["ws"]:
        if w["ref"] == opt("--workspace") and opt("--action") == "pin":
            w["pinned"] = True
    save()
elif cmd == "close-workspace":
    st["ws"] = [w for w in st["ws"] if w["ref"] != opt("--workspace")]; save()
elif cmd == "tree":
    for w in st["ws"]:
        if w["ref"] == opt("--workspace"):
            print("workspace " + w["ref"] + " " + w["title"])
            print("  pane pane:1")
            print("    surface surface:%d [terminal] Terminal" % (int(w["ref"].split(":")[1]) * 10))
'''


def executable(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


class Rig:
    def __init__(self, tmp):
        self.db = tmp / "cmux.json"
        self.log = tmp / "cmux.log"
        self.procs = []
        self.log.write_text("")
        self.db.write_text(json.dumps({"n": 3, "ws": [
            {"ref": "workspace:1", "title": "one", "sel": True, "pinned": False},
            {"ref": "workspace:2", "title": "two", "sel": False, "pinned": False}]}))
        self.env = dict(
            os.environ, REVIEW_WATCHER_HOME=str(tmp / "home"),
            REVIEW_WATCHER_GH=str(executable(tmp / "gh", GH)),
            REVIEW_WATCHER_CMUX=str(executable(tmp / "cmux", FAKE_CMUX)),
            REVIEW_WATCHER_NOTIFY=str(executable(tmp / "notify", "#!/bin/sh\nexit 0\n")),
            REVIEW_WATCHER_ALERTER="",
            REVIEW_WATCHER_CHECKOUTS="{}", REVIEW_WATCHER_CLAUDE_BIN="/bin/false",
            FAKE_CMUX_DB=str(self.db), FAKE_CMUX_LOG=str(self.log),
        )

    def ensure(self, call="ensure()", **extra):
        """workspace.ensure(...) run in a fresh interpreter; returns the status it printed."""
        code = ("import sys; sys.path.insert(0, %r); import workspace; print(workspace.%s)"
                % (str(WATCHER_DIR), call))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                           env=dict(self.env, **extra), timeout=30)
        assert r.returncode == 0, r.stderr
        return r.stdout.strip()

    def sends(self):
        return [c for c in self.calls() if c.startswith(("send ", "send-key "))]

    def pid_file(self):
        return pathlib.Path(self.env["REVIEW_WATCHER_HOME"]) / "view.pid"

    def view_alive(self):
        """Record a live process as the running view, the way queue_view does at start."""
        proc = subprocess.Popen(["sleep", "60"])
        self.procs.append(proc)
        sys.path.insert(0, str(WATCHER_DIR.parent / "watcher-core"))
        import view_restart
        assert view_restart.write(str(self.pid_file()), proc.pid)

    def workspaces(self):
        return json.loads(self.db.read_text())["ws"]

    def titles(self):
        return [w["title"] for w in self.workspaces()]

    def calls(self):
        return [l for l in self.log.read_text().splitlines() if l.strip()]

    def event(self, etype, n, rid, ts=SEEN, data=None):
        args = [sys.executable, str(EVENTS), "append", etype, "--repo", REPO, "--pr", str(n),
                "--request-id", rid, "--ts", ts]
        if data:
            args += ["--data", json.dumps(data)]
        subprocess.run(args, env=self.env, capture_output=True, text=True, check=True)

    def tick(self, **extra):
        env = dict(self.env, REVIEW_WATCHER_NOW=TICK, **extra)
        return subprocess.run(["bash", str(WATCHER)], capture_output=True, text=True,
                              env=env, timeout=60)

    def view_once(self, **extra):
        return subprocess.run(["bash", str(QUEUE_VIEW), "--once"], capture_output=True,
                              text=True, env=dict(self.env, **extra), timeout=30)


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    for proc in r.procs:
        proc.kill()
        proc.wait()


def test_tick_creates_reviews_workspace_at_top_then_recreates_after_close(rig):
    assert rig.tick().returncode == 0
    ws = rig.workspaces()
    assert ws[0]["title"] == TITLE
    assert ws[0]["pinned"] is True
    assert ws[0]["command"].endswith("queue-view.sh")
    assert os.path.isfile(ws[0]["command"])
    # a second tick with it in place changes nothing
    before = rig.workspaces()
    rig.tick()
    assert rig.workspaces() == before
    # close it, tick again: recreated at the top
    subprocess.run([rig.env["REVIEW_WATCHER_CMUX"], "close-workspace", "--workspace", ws[0]["ref"]],
                   env=rig.env, check=True)
    assert TITLE not in rig.titles()
    rig.tick()
    assert rig.titles() == [TITLE, "one", "two"]
    assert rig.workspaces()[0]["pinned"] is True


def test_tick_moves_displaced_workspace_back_to_top(rig):
    rig.tick()
    db = json.loads(rig.db.read_text())
    db["ws"].append(db["ws"].pop(0))  # Review Queue to the bottom
    rig.db.write_text(json.dumps(db))
    assert rig.titles()[-1] == TITLE
    rig.tick()
    assert rig.titles()[0] == TITLE


def test_unreachable_socket_is_noop_and_tick_succeeds(rig):
    r = rig.tick(FAKE_CMUX_MODE="fail")
    assert r.returncode == 0
    assert rig.titles() == ["one", "two"]
    assert not any(c.startswith("new-workspace") for c in rig.calls())


def test_queue_view_once_lists_entries_oldest_first_with_hint(rig):
    rig.event("request_seen", 12, "r2", "2026-11-04T09:10:00-08:00",
              {"title": "Second", "author": "bo"})
    rig.event("request_seen", 11, "r1", SEEN, {"title": "First", "author": "ana"})
    rig.event("review_ready", 11, "r1", "2026-11-04T09:20:00-08:00")
    out = rig.view_once().stdout
    assert out.index("# 11") < out.index("# 12")
    assert "ready" in out and "queued" in out
    assert "First" in out and "Second" in out
    assert "press Enter to open the oldest ready review" in out
    assert "#  AUTHOR  PR    STATE" in out
    assert "1  @ana    # 11  ready" in out and "   @bo     # 12  queued" in out
    assert ("Shortcuts: Enter (oldest ready), 1-9 (ready row by number), x1-x9 (dismiss that row), "
            "? (help).") in out


def test_queue_view_drops_review_once_opened(rig):
    rig.event("request_seen", 11, "r1", SEEN, {"title": "First"})
    rig.event("review_ready", 11, "r1", "2026-11-04T09:20:00-08:00")
    assert "# 11" in rig.view_once().stdout
    rig.event("approved", 11, "r1", "2026-11-04T09:30:00-08:00")
    assert "# 11" not in rig.view_once().stdout


def test_queue_view_says_wait_while_nothing_is_ready(rig):
    rig.event("request_seen", 11, "r1", SEEN, {"title": "First"})
    rig.event("review_started", 11, "r1", "2026-11-04T09:20:00-08:00")
    out = rig.view_once().stdout
    assert "running" in out
    assert "The review runs headless" in out
    assert "Next: nothing" not in out
    assert "press Enter" not in out


def test_queue_view_empty_queue_says_nothing_to_do(rig):
    out = rig.view_once().stdout
    assert "(queue empty)" in out
    assert "The watcher checks for review requests every 5 minutes" in out
    assert "Next: nothing" not in out


def test_queue_view_loop_picks_up_new_event_within_30_seconds(rig, tmp_path):
    out_file = tmp_path / "view.out"
    env = dict(rig.env, QUEUE_VIEW_REFRESH_SECONDS="1")
    with open(out_file, "w") as fh:
        proc = subprocess.Popen(["bash", str(QUEUE_VIEW)], env=env, stdout=fh,
                                stderr=subprocess.STDOUT)
    try:
        time.sleep(1.5)
        assert "# 77" not in out_file.read_text()
        rig.event("request_seen", 77, "rx", SEEN, {"title": "Brand new"})
        deadline = time.time() + 30
        while time.time() < deadline and "# 77" not in out_file.read_text():
            time.sleep(0.5)
        assert "# 77  queued" in out_file.read_text()
    finally:
        proc.kill()
        proc.wait()


def test_default_refresh_interval_is_30_seconds():
    p = subprocess.run([sys.executable, str(WATCHER_DIR / "config.py"), "show",
                        "QUEUE_VIEW_REFRESH_SECONDS"], capture_output=True, text=True,
                       env={k: v for k, v in os.environ.items()
                            if k != "QUEUE_VIEW_REFRESH_SECONDS"})
    assert p.stdout.strip() == "30"


def test_pill_updates_from_queue_view_when_watcher_cannot_reach_socket(rig):
    rig.event("request_seen", 11, "r1", SEEN, {"title": "T"})
    rig.event("review_ready", 11, "r1", "2026-11-04T09:20:00-08:00")
    rig.tick()  # creates the workspace
    rig.log.write_text("")
    # watcher side: socket dead, so no pill is written
    assert rig.tick(FAKE_CMUX_MODE="fail").returncode == 0
    # queue view runs inside cmux: socket reachable, pill updates
    rig.log.write_text("")
    rig.view_once()
    pill = [c for c in rig.calls() if c.startswith("set-status reviews 1 ready")]
    assert pill and "--workspace workspace:" in pill[0]


def test_queue_view_moves_displaced_workspace_back_to_top(rig):
    # launchd cannot reach the cmux socket, so the view (inside cmux) keeps the pin
    rig.tick()
    db = json.loads(rig.db.read_text())
    db["ws"].append(db["ws"].pop(0))  # Review Queue to the bottom
    rig.db.write_text(json.dumps(db))
    rig.view_once()
    assert rig.titles()[0] == TITLE
    assert rig.workspaces()[0]["pinned"] is True


def test_workspace_ensure_cli_creates_reviews_workspace(rig):
    # .cmux-startup.sh calls this from inside cmux at session start
    r = subprocess.run([sys.executable, str(QUEUE_VIEW.parent / "workspace.py"), "ensure"],
                       capture_output=True, text=True, env=rig.env, timeout=30)
    assert r.returncode == 0
    assert rig.titles()[0] == TITLE


def test_queue_view_never_recreates_closed_workspace(rig):
    # a view still running after its workspace was renamed or closed must not respawn one
    rig.view_once()
    assert TITLE not in rig.titles()
    assert not any(c.startswith("new-workspace") for c in rig.calls())


def test_review_watcher_title_is_renamed_not_duplicated(rig):
    db = json.loads(rig.db.read_text())
    db["ws"].insert(0, {"ref": "workspace:3", "title": "Review Watcher", "sel": False, "pinned": True})
    rig.db.write_text(json.dumps(db))
    rig.view_once()
    assert rig.titles() == [TITLE, "one", "two"]
    assert not any(c.startswith("new-workspace") for c in rig.calls())


def test_legacy_reviews_workspace_is_renamed_not_duplicated(rig):
    db = json.loads(rig.db.read_text())
    db["ws"].insert(0, {"ref": "workspace:3", "title": "Reviews", "sel": False, "pinned": True})
    rig.db.write_text(json.dumps(db))
    rig.view_once()
    assert rig.titles() == [TITLE, "one", "two"]
    assert not any(c.startswith("new-workspace") for c in rig.calls())


def run_view_with_input(rig, tmp_path, typed, until):
    """Loop mode with typed lines on stdin; returns all it printed once `until` shows, or after 15s.

    `typed` is one string, or a list of strings written with a pause between them, as a person
    types. A single write is one buffered read, so a view that re-execs would lose the rest.
    """
    env = dict(rig.env, QUEUE_VIEW_REFRESH_SECONDS="1")
    out_file = tmp_path / "view-input.out"
    with open(out_file, "w") as fh:
        proc = subprocess.Popen(["bash", str(QUEUE_VIEW)], env=env, stdin=subprocess.PIPE,
                                stdout=fh, stderr=subprocess.STDOUT, text=True)
    try:
        chunks = [typed] if isinstance(typed, str) else typed
        for index, chunk in enumerate(chunks):
            if index:
                time.sleep(3)  # let the re-exec'd view start reading stdin again
            proc.stdin.write(chunk)
            proc.stdin.flush()
        proc.stdin.close()
        proc.stdin = None  # Python < 3.13 communicate() raises ValueError on an already-closed stdin
        deadline = time.time() + 15
        while time.time() < deadline and until not in out_file.read_text():
            time.sleep(0.1)
    finally:
        proc.kill()
        proc.wait()
    return out_file.read_text()


def test_queue_view_runs_review_help_typed_in_pane(rig, tmp_path):
    want = "Queue states (🦉 Review Queue pane):"
    assert want in run_view_with_input(rig, tmp_path, "review-help\n", want)


def test_queue_view_refuses_other_commands(rig, tmp_path):
    want = ("git status: Only Enter, a ready number, x and a ready number, review-open [<pr#>], "
            "review-restore <pr#>, review-rerun <pr#>, review-dismiss <pr#>, review-queue-restart "
            "and review-help run here.")
    assert want in run_view_with_input(rig, tmp_path, "git status\n", want)


def test_queue_view_parse_maps_only_review_commands():
    from review_watcher_modules import load_review_watcher_modules
    (queue_view,) = load_review_watcher_modules("queue_view")
    assert queue_view.parse("review-open") == ["open"]
    assert queue_view.parse("review-open 21358") == ["open", "21358"]
    assert queue_view.parse("review-open #21358") == ["open", "21358"]
    assert queue_view.parse("reviews") is None
    assert queue_view.parse("review-help") == ["help"]
    assert queue_view.parse("review-open 1; ls") is None
    assert queue_view.parse("review-pane") is None
    assert queue_view.parse("review-queue") is None
    assert queue_view.parse("review-restore 21342") == ["restore", "21342"]
    assert queue_view.parse("review-rerun #21358") == ["rerun", "21358"]
    assert queue_view.parse("review-rerun") is None  # needs a PR
    assert queue_view.parse("review-restore") is None
    assert queue_view.parse("review-dismiss #21358") == ["dismiss", "21358"]
    assert queue_view.parse("review-dismiss") is None
    assert queue_view.parse("claude") is None


def test_queue_view_x_shortcut_maps_ready_row_to_dismiss():
    from review_watcher_modules import load_review_watcher_modules
    (queue_view,) = load_review_watcher_modules("queue_view")
    entries = [{"pr": 11, "state": "ready", "requested_at": "2026-11-04T09:00:00-08:00"},
               {"pr": 12, "state": "reminded", "requested_at": "2026-11-04T09:10:00-08:00"},
               {"pr": 13, "state": "queued", "requested_at": "2026-11-04T08:00:00-08:00"}]
    assert queue_view.shortcut("x1\n", entries) == "review-dismiss 11"
    assert queue_view.shortcut("X 2\n", entries) == "review-dismiss 12"
    assert queue_view.shortcut("x3\n", entries) is None  # no third ready row
    assert queue_view.shortcut("x\n", entries) == "x\n"  # bare x is not a shortcut
    assert queue_view.shortcut("xyz\n", entries) == "xyz"
    assert queue_view.shortcut("2\n", entries) == "review-open 12"


def test_queue_view_restart_typed_in_pane_reexecs_view(rig, tmp_path):
    # the view comes back (fresh process) and keeps reading typed lines
    want = "Queue states (🦉 Review Queue pane):"
    out = run_view_with_input(rig, tmp_path, ["review-queue-restart\n", "review-help\n"], want)
    assert want in out
    assert "review-queue-restart: Only" not in out


def test_queue_view_x_shortcut_dismisses_row(rig, tmp_path):
    for pr, rid, at in ((11, "r1", SEEN), (12, "r2", "2026-11-04T09:10:00-08:00")):
        rig.event("request_seen", pr, rid, at, {"title": f"T{pr}"})
        rig.event("review_ready", pr, rid, "2026-11-04T09:20:00-08:00")
    want = "Dismissed acme/app#12. It is out of the queue."
    out = run_view_with_input(rig, tmp_path, "x2\n", want)
    assert want in out
    assert "# 11" in rig.view_once().stdout and "# 12" not in rig.view_once().stdout


def test_queue_view_runs_open_request_from_banner(rig, tmp_path):
    wt = tmp_path / "wt"
    wt.mkdir()
    rig.event("request_seen", 11, "r1", SEEN, {"title": "First"})
    rig.event("review_ready", 11, "r1", "2026-11-04T09:20:00-08:00",
              {"session_id": "sess-1", "cwd": str(wt), "run_dir": "x"})
    req = pathlib.Path(rig.env["REVIEW_WATCHER_HOME"]) / "open-requests"
    req.mkdir(parents=True, exist_ok=True)
    (req / f"{time.time():.3f}-abc").write_text("11")
    rig.env["CMUX_WORKSPACE_ID"] = "ws-1"
    want = "Opened acme/app#11 in its own workspace"
    assert want in run_view_with_input(rig, tmp_path, "", want)
    assert not list(req.iterdir())
    assert any(c.startswith("new-workspace --cwd " + str(wt)) for c in rig.calls())


@pytest.mark.parametrize("typed", ["\n", "2\n"])
def test_queue_view_enter_or_pick_number_opens_ready_review(rig, tmp_path, typed):
    # Enter opens the oldest ready review (row 1); a pick number opens that ready row
    wt = tmp_path / "wt"
    wt.mkdir()
    for pr, rid, at in ((11, "r1", SEEN), (12, "r2", "2026-11-04T09:10:00-08:00")):
        rig.event("request_seen", pr, rid, at, {"title": f"T{pr}"})
        rig.event("review_ready", pr, rid, "2026-11-04T09:20:00-08:00",
                  {"session_id": f"sess-{pr}", "cwd": str(wt), "run_dir": "x"})
    rig.env["CMUX_WORKSPACE_ID"] = "ws-1"
    want = f"Opened acme/app#{11 if typed == chr(10) else 12} in its own workspace"
    assert want in run_view_with_input(rig, tmp_path, typed, want)


# --- view restart after a cmux restart -----------------------------------------------------


def restored_shell(rig):
    """cmux came back: Review Queue is first and pinned, but no view process exists."""
    db = json.loads(rig.db.read_text())
    db["ws"].insert(0, {"ref": "workspace:3", "title": TITLE, "sel": False, "pinned": True})
    rig.db.write_text(json.dumps(db))
    return rig.workspaces()


def test_ensure_restarts_view_in_restored_workspace_and_keeps_pin_and_order(rig):
    before = restored_shell(rig)
    assert rig.ensure() == "restarted"
    assert rig.workspaces() == before  # same workspaces, order and pins
    assert rig.sends() == [
        "send --surface surface:30 " + str(QUEUE_VIEW),
        "send-key --surface surface:30 Return",
    ]
    assert not any(c.startswith(("new-workspace", "close-workspace", "reorder-workspace",
                                 "rename-workspace")) for c in rig.calls())


def test_ensure_cli_prints_restarted(rig):
    restored_shell(rig)
    r = subprocess.run([sys.executable, str(WATCHER_DIR / "workspace.py"), "ensure"],
                       capture_output=True, text=True, env=rig.env, timeout=30)
    assert r.returncode == 0 and r.stdout.strip() == "restarted"


def test_ensure_with_view_running_starts_nothing_and_is_noop(rig):
    restored_shell(rig)
    rig.view_alive()
    assert rig.ensure() == "noop"
    assert rig.sends() == []


def test_ensure_restarts_when_recorded_view_has_exited(rig):
    restored_shell(rig)
    rig.view_alive()
    rig.procs[0].kill()
    rig.procs[0].wait()
    assert rig.ensure() == "restarted"


def test_ensure_restarts_when_recorded_pid_was_reused(rig):
    # a live pid with a different start time is some other process, not our view
    restored_shell(rig)
    rig.view_alive()
    pid = rig.pid_file().read_text().split()[0]
    rig.pid_file().write_text(pid + " Thu Jan  1 00:00:00 1970\n")
    assert rig.ensure() == "restarted"


def test_ensure_create_false_never_starts_a_view(rig):
    before = restored_shell(rig)
    assert rig.ensure("ensure(create=False)") == "noop"
    assert rig.sends() == []
    assert rig.workspaces() == before


def test_queue_view_redraw_never_starts_a_view(rig):
    # the redraw runs ensure(create=False) from inside the view; a restart there would respawn forever
    restored_shell(rig)
    rig.view_once()
    assert rig.sends() == []


def test_watcher_tick_never_starts_a_view(rig):
    restored_shell(rig)
    assert rig.tick().returncode == 0
    assert rig.sends() == []


def test_displaced_workspace_is_moved_pinned_and_restarted(rig):
    rig.tick()
    db = json.loads(rig.db.read_text())
    db["ws"].append(db["ws"].pop(0))  # Review Queue to the bottom, view gone
    rig.db.write_text(json.dumps(db))
    assert rig.ensure() == "restarted"
    assert rig.titles()[0] == TITLE and rig.workspaces()[0]["pinned"] is True
    assert len(rig.sends()) == 2


def test_ensure_restart_unreachable_socket_does_nothing(rig):
    restored_shell(rig)
    assert rig.ensure(FAKE_CMUX_MODE="fail") == "unreachable"
    assert not any(c.startswith("new-workspace") for c in rig.calls())


def test_ensure_does_not_claim_restart_when_send_fails(rig):
    restored_shell(rig)
    assert rig.ensure(FAKE_CMUX_MODE="send-fails") == "noop"


def test_queue_view_records_itself_so_ensure_leaves_it_alone(rig):
    restored_shell(rig)
    proc = subprocess.Popen(["bash", str(QUEUE_VIEW)], env=dict(rig.env, QUEUE_VIEW_REFRESH_SECONDS="1"),
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rig.procs.append(proc)
    deadline = time.time() + 20
    while time.time() < deadline and not rig.pid_file().exists():
        time.sleep(0.2)
    assert rig.ensure() == "noop"
    assert rig.sends() == []
    proc.kill()
    proc.wait()
    assert rig.ensure() == "restarted"
