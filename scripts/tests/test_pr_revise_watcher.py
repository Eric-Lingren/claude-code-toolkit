"""pr-revise watcher entrypoint (watcher.py) and its launchd job.

Nothing real runs: the worker script is a stub (PR_REVISE_WATCHER_PIPELINE), launchctl, cmux and
notify are fake binaries, alerter is off, poll decisions are injected, claude is a stub. State,
policy and the packet index live under tmp dirs.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from datetime import time as dtime
from pathlib import Path

import pytest

SHARED = Path(__file__).resolve().parents[2]
WATCHER = SHARED / "scripts" / "pr-revise-watcher"
sys.path.insert(0, str(WATCHER))

import config  # noqa: E402
import fact_answers  # noqa: E402
import packet_status  # noqa: E402
import probe  # noqa: E402
import reply_drafts  # noqa: E402
import revise_events  # noqa: E402
import run_supervision  # noqa: E402
import watcher  # noqa: E402

WIDGETS = "acme/widgets"      # policy entry, checkout exists, account cco
GADGETS = "acme/gadgets"      # policy entry, checkout missing
HOME_REPO = "acme/homebase"   # policy entry, checkout exists, account cch
NOPOLICY = "acme/none"
IN_HOURS = "2026-11-04T10:00:00-08:00"   # Wednesday
AFTER_HOURS = "2026-11-07T10:00:00-08:00"  # Saturday

WORKER_STUB = """#!/usr/bin/env python3
import json, os, sys, time
d = os.environ["STUB_DIR"]
args = sys.argv[1:]
rec = {"argv": args, "cwd": os.getcwd(),
       "env": {k: os.environ.get(k) for k in
               ("PR_REVISE_WORKER", "PR_REVISE_WORKTREE", "PR_REVISE_ALLOWED_DIRS", "CLAUDE_CONFIG_DIR")}}
with open(d + "/calls.jsonl", "a") as fh:
    fh.write(json.dumps(rec) + "\\n")
rdir = args[args.index("--run-dir") + 1]
while os.path.exists(d + "/hold"):
    time.sleep(0.05)
with open(rdir + "/run.json", "w") as fh:
    json.dump({"status": "done"}, fh)
"""

RECORDER = """#!/usr/bin/env bash
echo "$*" >> "$RECORD_LOG"
"""


def write_exec(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


class W:
    def __init__(self, tmp, monkeypatch):
        # These tests cover the out-of-hours gate, so pin the business-hours window.
        monkeypatch.setattr(config, "ACTIVE_WINDOW_START", dtime(8, 50))
        monkeypatch.setattr(config, "ACTIVE_WINDOW_END", dtime(18, 0))
        monkeypatch.setattr(config, "ACTIVE_WEEKDAYS", config.WEEKDAYS)
        self.tmp = tmp
        self.state = tmp / "state"
        for name in ("widgets", "homebase"):
            (tmp / name).mkdir()
        self.policy = tmp / "policy.json"
        self.write_policy({
            WIDGETS: {"local_path": str(tmp / "widgets"), "account": "cco"},
            GADGETS: {"local_path": str(tmp / "missing"), "account": "cco"},
            HOME_REPO: {"local_path": str(tmp / "homebase"), "account": "cch"},
        })
        self.stub_dir = tmp / "stub"
        self.stub_dir.mkdir()
        (self.stub_dir / "hold").write_text("")
        self.worker = write_exec(tmp / "worker.py", WORKER_STUB)
        self.notify_log = tmp / "notify.log"
        self.cmux_log = tmp / "cmux.log"
        notify = write_exec(tmp / "notify.sh", RECORDER.replace("RECORD_LOG", "NOTIFY_LOG"))
        cmux = write_exec(tmp / "cmux", RECORDER.replace("RECORD_LOG", "CMUX_LOG"))
        env = {
            "PR_REVISE_WATCHER_HOME": str(self.state), "PR_REVISE_WATCHER_NOW": IN_HOURS,
            "PR_REVISE_WATCHER_PIPELINE": str(self.worker), "STUB_DIR": str(self.stub_dir),
            "PR_REVISE_WATCHER_NOTIFY": str(notify), "PR_REVISE_WATCHER_CMUX": str(cmux),
            "PR_REVISE_WATCHER_ALERTER": "", "NOTIFY_LOG": str(self.notify_log),
            "CMUX_LOG": str(self.cmux_log), "PR_REVISE_WORKER_SETTINGS": str(tmp / "settings.json"),
        }
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        for attr, val in {
            "STATE_DIR": str(self.state), "STATE_PATH": str(self.state / "state.json"),
            "RUNS_DIR": str(self.state / "runs"), "EVENT_LOG": str(self.state / "events.jsonl"),
            "PACKET_INDEX": str(self.state / "packet-index.json"),
            "REPO_POLICY_PATH": str(self.policy), "WORKER_SETTINGS": str(tmp / "settings.json"),
            "NODE_BIN_DIR": str(tmp / "no-node"),
        }.items():
            monkeypatch.setattr(config, attr, val)
        self.prepared = []
        self.pass_probe()

    def write_policy(self, entries):
        self.policy.write_text(json.dumps(entries))

    def pass_probe(self):
        probe.write_record(config.STATE_DIR)

    def prepare(self, repo, number, rdir):
        wt = self.tmp / f"wt-{repo.replace('/', '_')}-{number}"
        wt.mkdir(exist_ok=True)
        self.prepared.append((repo, number))
        return str(wt), None

    def tick(self, decisions, at=None, **kw):
        kw.setdefault("due_check", False)  # the due check has its own tests below
        if at:
            os.environ["PR_REVISE_WATCHER_NOW"] = at
        called = []

        def poll_fn():
            called.append(1)
            return decisions
        watcher.tick(poll_fn=poll_fn, prepare=self.prepare, **kw)
        return called

    def calls(self):
        p = self.stub_dir / "calls.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def wait_calls(self, n):
        deadline = time.time() + 10
        while time.time() < deadline and len(self.calls()) < n:
            time.sleep(0.05)
        return self.calls()

    def release_and_wait(self):
        """Let every worker finish and exit (they leave their pipeline result behind)."""
        (self.stub_dir / "hold").unlink()
        deadline = time.time() + 10
        while time.time() < deadline:
            runs = [json.loads(p.read_text()) for p in (self.state / "runs").glob("*/run.json")]
            if runs and not any(run_supervision.pid_alive(r["pid"]) for r in runs):
                return
            time.sleep(0.05)
        raise AssertionError("workers did not exit")

    def hold(self):
        (self.stub_dir / "hold").write_text("")

    def state_json(self):
        return json.loads((self.state / "state.json").read_text())

    def events(self):
        p = self.state / "events.jsonl"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def event_types(self):
        return [e["type"] for e in self.events()]


@pytest.fixture
def w(tmp_path, monkeypatch):
    harness = W(tmp_path, monkeypatch)
    yield harness
    # a test that ends with a live worker must not leave it behind
    for p in (tmp_path / "state" / "runs").glob("*/run.json"):
        try:
            run_supervision.kill_group(json.loads(p.read_text())["pid"])
        except (OSError, ValueError, KeyError):
            pass


def start(repo, number, ids):
    return {"pr": f"{repo}#{number}", "decision": "start", "reason": "done-signal", "ids": ids}


def open_pr(repo, number):
    return {"pr": f"{repo}#{number}", "decision": "none", "reason": "no-new-signal", "ids": []}


def test_launch_oserror_keeps_state_and_other_prs_still_start(w):
    real = w.prepare

    def flaky(repo, number, rdir):
        if number == 1:
            raise OSError("disk full")
        return real(repo, number, rdir)
    w.prepare = flaky
    w.tick([start(WIDGETS, 1, ["a"]), start(WIDGETS, 2, ["b"])])
    prs = w.state_json()["prs"]
    assert prs[f"{WIDGETS}#1"]["next_ids"] == ["a"]   # seen ids kept for the next tick
    assert prs[f"{WIDGETS}#2"]["state"] == "running"


def test_poll_oserror_still_saves_state(w):
    def boom():
        raise OSError("gh unavailable")
    watcher.tick(poll_fn=boom, prepare=w.prepare)
    assert (w.state / "state.json").exists()


# --- one run per PR; later comments wait -------------------------------------------------


def test_one_run_per_pr_and_later_comments_wait_for_the_next_round(w):
    key = f"{WIDGETS}#7"
    w.tick([start(WIDGETS, 7, ["c1"])])
    assert len(w.wait_calls(1)) == 1
    assert w.state_json()["prs"][key]["state"] == "running"

    # New comments arrive while the run is live: no second worker, they wait.
    w.tick([start(WIDGETS, 7, ["c2"])])
    # launch (prepare + spawn + run.json) is synchronous inside tick, so a second worker would
    # already show here; no sleep needed.
    assert w.prepared == [(WIDGETS, 7)]
    assert len(list((w.state / "runs").glob("*/run.json"))) == 1
    assert len(w.wait_calls(1)) == 1
    rec = w.state_json()["prs"][key]
    assert rec["state"] == "running" and rec["next_ids"] == ["c2"]
    assert revise_events.RUN_WAITING in w.event_types()

    # The first run ends: the next tick closes it and starts round two for the waiting comments.
    w.release_and_wait()
    w.hold()
    w.tick([open_pr(WIDGETS, 7)])
    assert len(w.wait_calls(2)) == 2
    rec = w.state_json()["prs"][key]
    assert rec["state"] == "running" and rec["next_ids"] == []
    assert w.event_types().count(revise_events.RUN_DONE) == 1
    assert w.event_types().count(revise_events.RUN_STARTED) == 2


def test_rounds_keep_reviewers_title_and_state_time_for_the_pane(w):
    key = f"{WIDGETS}#8"
    d = dict(start(WIDGETS, 8, ["c1"]), reviewers=["ana"], title="Fix rounding")
    w.tick([d])
    w.wait_calls(1)
    rec = w.state_json()["prs"][key]
    assert rec["state"] == "running" and rec["title"] == "Fix rounding"
    assert rec["run_reviewers"] == ["ana"] and not rec.get("reviewers")
    assert rec["since"]
    # mid-run comments from someone else belong to the next round only
    w.tick([dict(start(WIDGETS, 8, ["c2"]), reviewers=["bo"])])
    rec = w.state_json()["prs"][key]
    assert rec["run_reviewers"] == ["ana"] and rec["reviewers"] == ["bo"]


def test_two_different_prs_run_side_by_side(w):
    w.tick([start(WIDGETS, 1, ["a"]), start(WIDGETS, 2, ["b"])])
    assert len(w.wait_calls(2)) == 2


# --- merge or close ----------------------------------------------------------------------


def test_merge_or_close_cancels_queued_work_and_marks_unreviewed_results_dead(w):
    key = f"{WIDGETS}#7"
    w.tick([start(WIDGETS, 7, ["c1"])])
    w.wait_calls(1)
    w.tick([start(WIDGETS, 7, ["c2"])])  # queued behind the live run
    run = run_supervision.read_run(config.RUNS_DIR, w.state_json()["prs"][key]["request_id"])
    packet_status.register(WIDGETS, 7, "feat/x", 1)                       # unreviewed result
    packet_status.register(WIDGETS, 8, "feat/y", 1, review_state="reviewed")
    packet_status.register(WIDGETS, 9, "feat/z", 1)                       # PR 9 stays open

    # PR 7 is no longer in the open list (merged or closed); PR 9 still is.
    w.tick([open_pr(WIDGETS, 9)])

    rec = w.state_json()["prs"][key]
    assert rec["state"] == "cancelled" and rec["next_ids"] == []
    deadline = time.time() + 5
    while run_supervision.pid_alive(run["pid"]) and time.time() < deadline:
        time.sleep(0.05)
    assert not run_supervision.pid_alive(run["pid"])
    assert packet_status.lookup(WIDGETS, pr=7) == "dead"
    assert packet_status.lookup(WIDGETS, pr=8) == "reviewed"
    assert packet_status.lookup(WIDGETS, pr=9) == "unreviewed"
    types = w.event_types()
    assert revise_events.RUN_CANCELLED in types and revise_events.PACKET_DEAD in types
    # nothing starts again for the closed PR
    w.tick([open_pr(WIDGETS, 9)])
    assert len(w.calls()) == 1


def test_a_failed_poll_cancels_nothing(w):
    key = f"{WIDGETS}#7"
    w.tick([start(WIDGETS, 7, ["c1"])])
    w.wait_calls(1)
    watcher.tick(poll_fn=lambda: (_ for _ in ()).throw(RuntimeError("gh down")), prepare=w.prepare)
    assert w.state_json()["prs"][key]["state"] == "running"


# --- policy eligibility ------------------------------------------------------------------


def test_repo_without_policy_entry_or_checkout_is_notify_only(w):
    w.tick([start(NOPOLICY, 1, ["a"]), start(GADGETS, 2, ["b"])])
    assert w.prepared == [] and not list((w.state / "runs").glob("*/run.json"))
    assert w.calls() == []
    assert w.state_json()["prs"] == {}
    assert w.event_types().count(revise_events.NOTIFY_ONLY) == 2
    assert w.notify_log.read_text().count("--title") == 2
    # the same feedback announces once, not every tick
    w.tick([start(NOPOLICY, 1, ["a"]), start(GADGETS, 2, ["b"])])
    assert w.notify_log.read_text().count("--title") == 2


def test_adding_a_repo_needs_only_a_policy_entry(w):
    w.tick([start(NOPOLICY, 1, ["a"])])
    assert w.calls() == []
    (w.tmp / "newrepo").mkdir()
    entries = json.loads(w.policy.read_text())
    entries[NOPOLICY] = {"local_path": str(w.tmp / "newrepo"), "account": "cco"}
    w.write_policy(entries)
    w.tick([start(NOPOLICY, 1, ["a2"])])
    calls = w.wait_calls(1)
    assert len(calls) == 1 and calls[0]["argv"][calls[0]["argv"].index("--repo") + 1] == NOPOLICY


# --- worker launch -----------------------------------------------------------------------


def test_worker_is_launched_with_flag_allowlist_and_profile_from_repo_policy(w):
    w.tick([start(WIDGETS, 7, ["c1"]), start(HOME_REPO, 3, ["h1"])])
    calls = {c["argv"][c["argv"].index("--repo") + 1]: c for c in w.wait_calls(2)}
    office, home = calls[WIDGETS], calls[HOME_REPO]
    assert office["argv"][:1] == ["run"] and "--pr" in office["argv"]
    assert office["env"]["PR_REVISE_WORKER"] == "1"
    wt = str(w.tmp / "wt-acme_widgets-7")
    assert office["env"]["PR_REVISE_WORKTREE"] == wt
    assert office["argv"][office["argv"].index("--worktree") + 1] == wt
    assert os.path.realpath(office["cwd"]) == os.path.realpath(wt)
    out_dir = office["argv"][office["argv"].index("--run-dir") + 1]
    assert office["env"]["PR_REVISE_ALLOWED_DIRS"].split(":")[0] == os.path.dirname(out_dir)
    assert office["env"]["CLAUDE_CONFIG_DIR"] == os.path.expanduser("~/.cco")
    assert home["env"]["CLAUDE_CONFIG_DIR"] == os.path.expanduser("~/.cch")
    assert home["env"]["PR_REVISE_WORKER"] == "1"


def test_worker_run_dir_does_not_clobber_the_supervision_run_json(w):
    w.tick([start(WIDGETS, 7, ["c1"])])
    call = w.wait_calls(1)[0]
    out = call["argv"][call["argv"].index("--run-dir") + 1]
    assert os.path.basename(out) == "out"
    assert "pid" in json.loads(Path(os.path.dirname(out), "run.json").read_text())


def test_runner_never_launches_without_a_passing_probe(w):
    probe.clear_record(config.STATE_DIR)
    w.tick([start(WIDGETS, 7, ["c1"])])
    assert w.prepared == [] and not list((w.state / "runs").glob("*/run.json"))
    assert w.calls() == []
    assert revise_events.PROBE_REFUSED in w.event_types()
    assert w.notify_log.read_text().count("--title") == 1
    w.tick([open_pr(WIDGETS, 7)])  # banner is once; the queued comments are kept
    assert w.notify_log.read_text().count("--title") == 1
    assert w.state_json()["prs"][f"{WIDGETS}#7"]["next_ids"] == ["c1"]
    w.pass_probe()
    w.tick([open_pr(WIDGETS, 7)])
    assert len(w.wait_calls(1)) == 1


# --- hours, timeouts ---------------------------------------------------------------------


def test_outside_active_hours_polls_nothing_until_the_manual_window_opens(w):
    assert w.tick([start(WIDGETS, 7, ["c1"])], at=AFTER_HOURS) == []
    assert w.calls() == []
    os.environ["PR_REVISE_WATCHER_NOW"] = AFTER_HOURS
    watcher.open_manual_window()
    assert w.tick([start(WIDGETS, 7, ["c1"])], at=AFTER_HOURS) == [1]
    assert len(w.wait_calls(1)) == 1


def test_no_live_runs_view_mutes_the_tick_until_a_view_starts(w, monkeypatch, tmp_path):
    # Closing the Revise Queue pane kills its view: no poll, no new runs on this machine.
    monkeypatch.delenv("WATCHER_SKIP_VIEW_GATE")
    monkeypatch.setattr(config, "VIEW_PID_FILE", str(tmp_path / "view.pid"))
    assert w.tick([start(WIDGETS, 7, ["c1"])]) == []
    assert w.calls() == []
    import view_restart
    view_restart.write(config.VIEW_PID_FILE)  # this test process stands in for a live view
    assert w.tick([start(WIDGETS, 7, ["c1"])]) == [1]
    assert len(w.wait_calls(1)) == 1


def test_a_run_past_the_limit_is_killed_and_fails_even_after_hours(w, monkeypatch):
    w.tick([start(WIDGETS, 7, ["c1"])])
    w.wait_calls(1)
    monkeypatch.setenv("PR_REVISE_WATCHER_TIMEOUT_SECONDS", "0.01")
    time.sleep(0.1)
    w.tick([], at=AFTER_HOURS)
    rec = w.state_json()["prs"][f"{WIDGETS}#7"]
    assert rec["state"] == "failed"
    failed = [e for e in w.events() if e["type"] == revise_events.RUN_FAILED]
    assert failed and failed[0]["data"].get("timeout") is True
    # exactly one timeout banner; the generic failure banner is not also raised
    log = w.notify_log.read_text()
    assert log.count("Run hit its time limit") == 1
    assert "PR revise run failed" not in log


def test_config_values():
    assert config.CHECK_INTERVAL_MINUTES == 2
    assert config.POLL_INTERVAL_MINUTES == 5
    assert config.RUN_TIMEOUT_MINUTES == 30
    assert config.TIMEZONE == "America/Los_Angeles"
    assert (config.ACTIVE_WINDOW_START.hour, config.ACTIVE_WINDOW_START.minute) == (0, 0)
    assert (config.ACTIVE_WINDOW_END.hour, config.ACTIVE_WINDOW_END.minute) == (23, 59)
    assert config.ACTIVE_WEEKDAYS == (0, 1, 2, 3, 4, 5, 6)
    assert config.WEEKDAYS == (0, 1, 2, 3, 4)
    assert config.IDENTITY.label == "local.pr-revise-watcher"
    assert config.IDENTITY.worker_env_flag == "PR_REVISE_WORKER"


# --- claude calls inherit the guard wiring ------------------------------------------------

CLAUDE_STUB = """#!/usr/bin/env python3
import json, os, sys
sys.stdin.read()
with open(os.environ["STUB_DIR"] + "/claude.json", "w") as fh:
    json.dump({"argv": sys.argv[1:], "env": {k: os.environ.get(k) for k in
               ("PR_REVISE_WORKER", "PR_REVISE_WORKTREE", "CLAUDE_CONFIG_DIR", "PR_REVISE_ALLOWED_DIRS")}}, fh)
print(json.dumps({"reply_body": "ok", "result": json.dumps({"verdict": "VERIFIED_TRUE"})}))
"""


def check_claude_call(w):
    rec = json.loads((w.stub_dir / "claude.json").read_text())
    argv = rec["argv"]
    settings = json.loads(Path(argv[argv.index("--settings") + 1]).read_text())
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert "pr-revise-worker-guard.sh" in hook
    assert rec["env"]["PR_REVISE_WORKER"] == "1"
    assert rec["env"]["PR_REVISE_WORKTREE"] == str(w.tmp / "widgets")
    assert rec["env"]["CLAUDE_CONFIG_DIR"] == os.path.expanduser("~/.cco")
    assert rec["env"]["PR_REVISE_ALLOWED_DIRS"] == str(w.tmp / "run")


def test_every_claude_call_gets_settings_wiring_flag_worktree_and_profile(w, monkeypatch):
    stub = write_exec(w.tmp / "claude-stub", CLAUDE_STUB)
    monkeypatch.setenv("PR_REVISE_CLAUDE_BIN", str(stub))
    config.set_worker_context(repo=WIDGETS, worktree=str(w.tmp / "widgets"),
                              allowed_dirs=[str(w.tmp / "run")], policy_path=str(w.policy))
    try:
        fact_answers.call_claude("investigator-code", {"comment": {"id": "c"}})
        check_claude_call(w)
        (w.stub_dir / "claude.json").unlink()
        reply_drafts.call_claude(str(stub), {"comment": {"id": "c"}})
        check_claude_call(w)
    finally:
        config.set_worker_context()


def test_claude_binary_defaults_to_an_absolute_path(monkeypatch):
    monkeypatch.delenv("PR_REVISE_CLAUDE_BIN", raising=False)
    monkeypatch.delenv("REPLY_DRAFTS_CLAUDE_BIN", raising=False)
    assert os.path.isabs(config.claude_bin())
    assert config.claude_cmd("-p")[0] == config.claude_bin()


def test_pipeline_run_sets_the_worker_context_for_its_claude_calls(w, monkeypatch):
    import pipeline
    seen = {}

    def collect(repo, pr, hostname=None):
        seen["env"] = config.claude_env()
        raise RuntimeError("stop here")
    pipeline.run(WIDGETS, 7, worktree=str(w.tmp / "widgets"), run_dir=str(w.tmp / "run"),
                 steps={"collect": collect})
    try:
        assert seen["env"]["PR_REVISE_WORKER"] == "1"
        assert seen["env"]["PR_REVISE_WORKTREE"] == str(w.tmp / "widgets")
        assert seen["env"]["CLAUDE_CONFIG_DIR"] == os.path.expanduser("~/.cco")
    finally:
        config.set_worker_context()


# --- launchd job -------------------------------------------------------------------------

FAKE_LAUNCHCTL = """#!/usr/bin/env bash
echo "$*" >> "$FAKE_LOG"
if [ "$1" = "print" ]; then [ -f "$FAKE_LOADED" ] && echo "state = running" && exit 0; exit 113; fi
if [ "$1" = "bootstrap" ]; then touch "$FAKE_LOADED"; fi
if [ "$1" = "bootout" ]; then rm -f "$FAKE_LOADED"; fi
exit 0
"""


@pytest.fixture
def launchd(tmp_path):
    if shutil.which("plutil") is None:
        pytest.skip("plutil not available")
    agents = tmp_path / "agents"
    agents.mkdir()
    review_plist = agents / "local.review-watcher.plist"
    review_plist.write_text("review watcher plist")
    fake = write_exec(tmp_path / "launchctl", FAKE_LAUNCHCTL)
    env = {**os.environ, "FAKE_LOG": str(tmp_path / "launchctl.log"),
           "FAKE_LOADED": str(tmp_path / "loaded"),
           "PR_REVISE_WATCHER_LAUNCHCTL": str(fake),
           "PR_REVISE_WATCHER_LAUNCH_AGENTS_DIR": str(agents),
           "PR_REVISE_WATCHER_HOME": str(tmp_path / "state"), "PR_REVISE_WATCHER_SKIP_PROBE": "1"}
    for k in ("PR_REVISE_WATCHER_LABEL", "REVIEW_WATCHER_LABEL"):
        env.pop(k, None)

    def run(verb):
        return subprocess.run(["bash", str(WATCHER / "launchd.sh"), verb], env=env,
                              capture_output=True, text=True)
    return run, agents, review_plist, tmp_path / "launchctl.log"


def test_install_and_uninstall_touch_only_this_watchers_job(launchd):
    run, agents, review_plist, log = launchd
    r = run("install")
    assert r.returncode == 0, r.stderr
    plist = agents / "local.pr-revise-watcher.plist"
    text = plist.read_text()
    assert "<string>local.pr-revise-watcher</string>" in text
    assert "<integer>120</integer>" in text
    assert str(WATCHER / "watcher.sh") in text
    assert review_plist.read_text() == "review watcher plist"
    assert "local.pr-revise-watcher" in log.read_text()
    assert "review-watcher" not in log.read_text()

    assert run("status").returncode == 0

    r = run("uninstall")
    assert r.returncode == 0, r.stderr
    assert not plist.exists()
    assert review_plist.read_text() == "review watcher plist"
    assert "review-watcher" not in log.read_text()
    assert (agents / "local.review-watcher.plist").exists()


def test_launchd_usage_error(launchd):
    run, *_ = launchd
    assert run("bogus").returncode == 2


def test_prepare_failure_keeps_the_round_and_retries_once_then_alerts(w):
    key = f"{WIDGETS}#9"
    fails = {"n": 2}
    real = w.prepare

    def flaky(repo, number, rdir):
        if fails["n"]:
            fails["n"] -= 1
            return None, "worktree busy"
        return real(repo, number, rdir)

    watcher.tick(poll_fn=lambda: [start(WIDGETS, 9, ["c1"])], prepare=flaky)
    rec = w.state_json()["prs"][key]
    assert rec["next_ids"] == ["c1"] and rec.get("retrying")
    assert w.calls() == []

    # the retry fails too: gives up and drops the ids
    watcher.tick(poll_fn=lambda: [open_pr(WIDGETS, 9)], prepare=flaky)
    rec = w.state_json()["prs"][key]
    assert rec["next_ids"] == [] and not rec.get("retrying")
    assert w.event_types().count(revise_events.RUN_FAILED) == 2


def test_claude_env_leaves_worktree_unset_when_none_given():
    config.set_worker_context()
    env = config.claude_env(base={"PATH": "/bin"})
    assert "PR_REVISE_WORKTREE" not in env
    assert env["PR_REVISE_WORKER"] == "1"


# --- due check (2 minute tick, 10 minute poll) --------------------------------------------


def _at(minutes, base=IN_HOURS):
    from datetime import datetime, timedelta
    return (datetime.fromisoformat(base) + timedelta(minutes=minutes)).isoformat()


def test_idle_tick_makes_no_gh_call_and_exits_fast(w, monkeypatch):
    gh_log = w.tmp / "gh.log"
    gh = write_exec(w.tmp / "gh", '#!/usr/bin/env bash\necho "$*" >> "' + str(gh_log) + '"\n')
    monkeypatch.setenv("PR_REVISE_WATCHER_GH", str(gh))
    assert w.tick([open_pr(WIDGETS, 1)], due_check=True) == [1]  # first tick: regular poll
    started = time.time()
    for minutes in (1, 2, 3):  # idle ticks between regular polls
        assert w.tick([open_pr(WIDGETS, 1)], at=_at(minutes), due_check=True) == []
    assert time.time() - started < 2
    assert not gh_log.exists()


def test_regular_poll_stays_on_the_5_minute_cadence(w):
    polls = [bool(w.tick([open_pr(WIDGETS, 1)], at=_at(m), due_check=True))
             for m in (0, 2, 4, 6, 8, 10, 12, 20)]
    assert polls == [True, False, True, False, True, False, True, True]


def test_pending_pr_starts_within_one_tick_of_ready_at(w):
    from datetime import datetime
    import poll as poll_mod
    t0 = datetime.fromisoformat(IN_HOURS).timestamp()
    w.tick([open_pr(WIDGETS, 1)], due_check=True)  # poll at minute 0
    poll_mod.save_state({f"{WIDGETS}#1": {"seen": [], "pending": ["c1"], "clock": t0 - 17 * 60}})  # ready_at: minute 3
    assert w.tick([open_pr(WIDGETS, 1)], at=_at(2), due_check=True) == []  # not due yet
    assert w.tick([start(WIDGETS, 1, ["c1"])], at=_at(3.5), due_check=True) == [1]  # poll not due, ready_at is
    assert len(w.wait_calls(1)) == 1


def test_a_live_run_is_due_but_does_not_poll(w):
    w.tick([start(WIDGETS, 1, ["c1"])], due_check=True)
    w.wait_calls(1)
    assert w.tick([open_pr(WIDGETS, 1)], at=_at(2), due_check=True) == []
    assert w.state_json()["prs"][f"{WIDGETS}#1"]["state"] == "running"
    assert watcher.due_reason(w.state_json(), watcher.now().timestamp(), False) == "running"


def test_a_just_finished_run_is_due_right_away(w):
    w.tick([start(WIDGETS, 1, ["c1"])], due_check=True)
    w.wait_calls(1)
    w.release_and_wait()
    # 2 minutes later: not a regular poll slot, but the finished run makes the tick normal
    assert w.tick([open_pr(WIDGETS, 1)], at=_at(2), due_check=True) == [1]
    assert w.state_json()["prs"][f"{WIDGETS}#1"]["state"] == "done"


def test_due_check_respects_active_hours(w):
    assert w.tick([start(WIDGETS, 1, ["c1"])], at=AFTER_HOURS, due_check=True) == []
    assert w.calls() == []
