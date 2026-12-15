"""pr-revise watcher detection poll: triggers, quiet clock, non-triggers, dedupe, pagination.

gh is replaced by tests/fixtures/pr-revise-watcher/fake_gh.py; no model is ever called (the
actionability check is injected). State lives in a tmp PR_REVISE_WATCHER_HOME.
"""
import json
import sys
from pathlib import Path

import pytest

SHARED = Path(__file__).resolve().parents[2]
WATCHER = SHARED / "scripts" / "pr-revise-watcher"
FAKE_GH = Path(__file__).resolve().parent / "fixtures" / "pr-revise-watcher" / "fake_gh.py"
sys.path.insert(0, str(WATCHER))

import poll  # noqa: E402

REPO = "acme/widgets"
ME = "me"
T0 = 1_000_000.0
QUIET = 20 * 60


def user(login):
    return {"login": login, "__typename": "User"}


def bot(login):
    return {"login": login, "__typename": "Bot"}


def review(rid, state, body, author):
    return {"id": rid, "databaseId": 1, "state": state, "body": body, "url": "u", "author": author}


def comment(cid, body, author):
    return {"id": cid, "databaseId": 1, "body": body, "url": "u", "createdAt": "t", "author": author}


def thread(tid, comments, resolved=False):
    return {"id": tid, "isResolved": resolved, "path": "a.py", "line": 1, "comments": comments}


class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.path = tmp_path / "fx.json"
        self.fx = {"viewer": ME, "prs": [], "by_pr": {}}
        monkeypatch.setenv("PR_REVISE_WATCHER_GH", str(FAKE_GH))
        monkeypatch.setenv("PR_REVISE_FAKE_FIXTURE", str(self.path))
        monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(tmp_path / "state"))
        self.calls = []

    def pr(self, number=1, reviews=(), comments=(), threads=()):
        if not any(p["number"] == number for p in self.fx["prs"]):
            self.fx["prs"].append({"number": number, "repository": {"nameWithOwner": REPO}})
        self.fx["by_pr"][str(number)] = {"reviews": list(reviews), "comments": list(comments),
                                         "threads": list(threads)}

    def tick(self, now, actionable=lambda item: True):
        self.path.write_text(json.dumps(self.fx))
        self.calls.append(actionable)
        return {d["pr"]: d for d in poll.poll(now=now, actionable=actionable)}


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


KEY = REPO + "#1"


@pytest.mark.parametrize("kw,reason", [
    ({"reviews": [review("R1", "CHANGES_REQUESTED", "", user("alice"))]}, "done-signal"),
    ({"reviews": [review("R1", "APPROVED", "ship it, but rename x", user("alice"))]}, "done-signal"),
    ({"reviews": [review("R1", "COMMENTED", "please rename", user("alice"))]}, "done-signal"),
    ({"comments": [comment("C1", "please fix the typo", user("alice"))]}, "done-signal"),
])
def test_done_signal_starts_on_next_tick(env, kw, reason):
    env.pr(**kw)
    d = env.tick(T0)[KEY]
    assert d["decision"] == "start" and d["reason"] == reason


def test_start_carries_reviewers_and_title_for_the_pane(env):
    # the Revise Queue pane shows who wrote this round's comments, and the PR title
    env.pr(reviews=[review("R1", "CHANGES_REQUESTED", "", user("bo"))],
           threads=[thread("T1", [comment("C1", "nit", user("alice"))])])
    env.fx["prs"][0]["title"] = "Fix ledger rounding"
    d = env.tick(T0)[KEY]
    assert d["decision"] == "start"
    assert d["reviewers"] == ["alice", "bo"] and d["title"] == "Fix ledger rounding"


@pytest.mark.parametrize("kw", [
    {"reviews": [review("R1", "COMMENTED", "summary", bot("cursor[bot]"))]},
    {"reviews": [review("R1", "COMMENTED", "summary", bot("metronaut"))]},
    {"comments": [comment("C1", "Bugbot found 2 issues", bot("cursor[bot]"))]},
    {"comments": [comment("C1", "FYI I rebased", user(ME))]},
    {"comments": [comment("C1", "bugbot run", user(ME))]},
    {"reviews": [review("R1", "COMMENTED", "my note", user(ME))]},
    {"threads": [thread("T1", [comment("C1", "nit", user("alice")), comment("C2", "done", user(ME))],
                        resolved=True)]},
    {"reviews": [review("R1", "DISMISSED", "", user("alice"))]},
])
def test_non_triggers_start_nothing(env, kw):
    env.pr(**kw)
    assert env.tick(T0)[KEY]["decision"] == "none"
    assert env.tick(T0 + 10 * QUIET)[KEY]["decision"] == "none"


def test_reply_in_others_thread_is_non_trigger(env):
    # Thread started by alice and already seen; the viewer's later reply must not trigger.
    t = thread("T1", [comment("C1", "nit", user("alice"))])
    env.pr(threads=[t])
    env.tick(T0)
    env.tick(T0 + QUIET)  # alice's inline now started
    t["comments"].append(comment("C2", "will do", user(ME)))
    env.pr(threads=[t])
    assert env.tick(T0 + 5 * QUIET)[KEY]["decision"] == "none"


def test_non_actionable_pr_comment_is_silent(env):
    env.pr(comments=[comment("C1", "thanks!", user("alice"))])
    d = env.tick(T0, actionable=lambda item: False)[KEY]
    assert d["decision"] == "none"
    assert env.tick(T0 + QUIET, actionable=lambda item: False)[KEY]["decision"] == "none"


def test_actionability_check_gets_pr_level_body(env):
    seen = []
    env.pr(comments=[comment("C1", "do the thing", user("alice"))])
    env.tick(T0, actionable=lambda item: seen.append(item) or True)
    assert seen and seen[0]["body"] == "do the thing" and seen[0]["kind"] == "pr-comment"


@pytest.mark.parametrize("author", [user("alice"), bot("cursor[bot]"), bot("metronaut")])
def test_inline_waits_for_quiet(env, author):
    env.pr(threads=[thread("T1", [comment("C1", "bug here", author)])])
    d = env.tick(T0)[KEY]
    assert d["decision"] == "wait" and d["ready_at"] == T0 + QUIET
    assert env.tick(T0 + QUIET - 1)[KEY]["decision"] == "wait"
    d = env.tick(T0 + QUIET)[KEY]
    assert d["decision"] == "start" and d["ids"] == ["C1"]
    assert env.tick(T0 + QUIET + 1)[KEY]["decision"] == "none"


def test_new_inline_signal_resets_clock(env):
    t = thread("T1", [comment("C1", "one", user("alice"))])
    env.pr(threads=[t])
    env.tick(T0)
    t["comments"].append(comment("C2", "two", bot("cursor[bot]")))
    env.pr(threads=[t])
    d = env.tick(T0 + QUIET - 60)[KEY]
    assert d["decision"] == "wait" and d["ready_at"] == T0 + QUIET - 60 + QUIET
    assert env.tick(T0 + QUIET + 60)[KEY]["decision"] == "wait"
    d = env.tick(T0 + 2 * QUIET - 60)[KEY]
    assert d["decision"] == "start" and d["ids"] == ["C1", "C2"]


def _iso(epoch):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tick_env_now(env, monkeypatch, now):
    """Tick with the clock supplied only through PR_REVISE_WATCHER_NOW."""
    monkeypatch.setenv("PR_REVISE_WATCHER_NOW", _iso(now))
    env.path.write_text(json.dumps(env.fx))
    return {d["pr"]: d for d in poll.poll(actionable=lambda item: True)}


def _timed(cid, created, author=None):
    c = comment(cid, "x", author or user("alice"))
    c["createdAt"] = created
    return c


def test_clock_is_the_comment_created_time_not_detection_time(env, monkeypatch):
    posted = T0
    env.pr(threads=[thread("T1", [_timed("C1", _iso(posted))])])
    d = _tick_env_now(env, monkeypatch, T0 + 600)[KEY]  # detected 10 minutes late
    assert d["decision"] == "wait" and d["ready_at"] == posted + QUIET
    d = _tick_env_now(env, monkeypatch, posted + QUIET)[KEY]
    assert d["decision"] == "start" and d["ids"] == ["C1"]


def test_clock_uses_newest_created_time_among_new_signals(env, monkeypatch):
    env.pr(threads=[thread("T1", [_timed("C1", _iso(T0)), _timed("C2", _iso(T0 + 120))])])
    d = _tick_env_now(env, monkeypatch, T0 + 600)[KEY]
    assert d["ready_at"] == T0 + 120 + QUIET


def test_future_created_time_is_capped_at_now(env, monkeypatch):
    env.pr(threads=[thread("T1", [_timed("C1", _iso(T0 + 3600))])])
    d = _tick_env_now(env, monkeypatch, T0)[KEY]
    assert d["decision"] == "wait" and d["ready_at"] == T0 + QUIET


@pytest.mark.parametrize("created", [None, "", "not-a-time", "t", 12345])
def test_missing_or_invalid_created_time_falls_back_to_now(env, monkeypatch, created):
    c = comment("C1", "x", user("alice"))
    if created is None:
        del c["createdAt"]
    else:
        c["createdAt"] = created
    env.pr(threads=[thread("T1", [c])])
    d = _tick_env_now(env, monkeypatch, T0 + 600)[KEY]
    assert d["decision"] == "wait" and d["ready_at"] == T0 + 600 + QUIET


def test_newer_inline_signal_resets_clock_from_its_created_time(env, monkeypatch):
    t = thread("T1", [_timed("C1", _iso(T0))])
    env.pr(threads=[t])
    assert _tick_env_now(env, monkeypatch, T0 + 60)[KEY]["ready_at"] == T0 + QUIET
    t["comments"].append(_timed("C2", _iso(T0 + 600), bot("cursor[bot]")))
    env.pr(threads=[t])
    d = _tick_env_now(env, monkeypatch, T0 + 900)[KEY]
    assert d["decision"] == "wait" and d["ready_at"] == T0 + 600 + QUIET
    assert _tick_env_now(env, monkeypatch, T0 + 600 + QUIET - 1)[KEY]["decision"] == "wait"
    d = _tick_env_now(env, monkeypatch, T0 + 600 + QUIET)[KEY]
    assert d["decision"] == "start" and d["ids"] == ["C1", "C2"]


def test_review_submitted_time_starts_the_clock(env, monkeypatch):
    r = review("R1", "COMMENTED", "", user("alice"))
    r["submittedAt"] = _iso(T0)
    env.pr(reviews=[r])
    d = _tick_env_now(env, monkeypatch, T0 + 600)[KEY]
    assert d["decision"] == "wait" and d["ready_at"] == T0 + QUIET


def test_quiet_seconds_and_done_signal_unchanged(env, monkeypatch):
    assert poll.QUIET_SECONDS == 20 * 60
    c = comment("C1", "please fix", user("alice"))
    c["createdAt"] = _iso(T0 - 5 * QUIET)
    env.pr(comments=[c])
    d = _tick_env_now(env, monkeypatch, T0)[KEY]
    assert d["decision"] == "start" and d["reason"] == "done-signal"


def test_clock_is_per_pr(env):
    env.pr(1, threads=[thread("T1", [comment("C1", "a", user("alice"))])])
    env.tick(T0)
    env.pr(2, threads=[thread("T2", [comment("C2", "b", user("alice"))])])
    out = env.tick(T0 + QUIET)
    assert out[KEY]["decision"] == "start"
    assert out[REPO + "#2"]["decision"] == "wait"


def test_own_thread_starter_judged_by_check(env):
    env.pr(threads=[thread("T1", [comment("C1", "TODO: handle empty", user(ME))])])
    d = env.tick(T0, actionable=lambda item: True)[KEY]
    assert d["decision"] == "wait"
    env.pr(threads=[thread("T2", [comment("C2", "explaining this", user(ME))])])
    d = env.tick(T0 + 10 * QUIET, actionable=lambda item: False)[KEY]
    assert d["decision"] in ("start", "none")
    assert "C2" not in d["ids"]


def test_lone_human_commented_review_is_work_in_flight(env):
    env.pr(reviews=[review("R1", "COMMENTED", "", user("alice"))])
    d = env.tick(T0)[KEY]
    assert d["decision"] == "wait" and d["reason"] == "inline-quiet-wait"
    assert env.tick(T0 + QUIET)[KEY]["decision"] == "start"


def test_done_signal_flushes_pending_inline(env):
    env.pr(threads=[thread("T1", [comment("C1", "x", user("alice"))])])
    env.tick(T0)
    env.pr(threads=[thread("T1", [comment("C1", "x", user("alice"))])],
           reviews=[review("R1", "CHANGES_REQUESTED", "", user("alice"))])
    d = env.tick(T0 + 60)[KEY]
    assert d["decision"] == "start" and set(d["ids"]) == {"R1", "C1"}


def test_dedupe_by_node_id_across_ticks(env):
    env.pr(reviews=[review("R1", "CHANGES_REQUESTED", "", user("alice"))])
    assert env.tick(T0)[KEY]["decision"] == "start"
    assert env.tick(T0 + 60)[KEY]["decision"] == "none"
    # A fresh process (state reloaded from disk) still dedupes.
    assert env.tick(T0 + 120)[KEY]["decision"] == "none"
    env.pr(reviews=[review("R1", "CHANGES_REQUESTED", "", user("alice")),
                    review("R2", "CHANGES_REQUESTED", "", user("alice"))])
    d = env.tick(T0 + 180)[KEY]
    assert d["decision"] == "start" and d["ids"] == ["R2"]
    state = json.loads(Path(poll.state_path()).read_text())
    assert set(state[KEY]["seen"]) == {"R1", "R2"}


def test_pagination_beyond_100_fully_read(env):
    # 102 PRs: the trigger on the last one sits on page 2. PR 1 has 105 reviews, trigger last.
    for n in range(1, 103):
        env.pr(n)
    env.pr(102, reviews=[review("RX", "CHANGES_REQUESTED", "", user("alice"))])
    revs = [review("N%d" % i, "COMMENTED", "x", bot("cursor[bot]")) for i in range(104)]
    revs.append(review("RLAST", "CHANGES_REQUESTED", "", user("alice")))
    env.pr(1, reviews=revs)
    out = env.tick(T0)
    assert len(out) == 102
    assert out[REPO + "#102"]["decision"] == "start"
    assert out[KEY]["decision"] == "start" and out[KEY]["ids"] == ["RLAST"]


def test_default_notifier_runs_notify_command_with_title_message_group(tmp_path, monkeypatch):
    """default_notifier builds its AlertSpec for real and reaches notify; poll() swallows
    exceptions, so a wiring error would otherwise go unseen."""
    out = tmp_path / "args.json"
    rec = tmp_path / "notify.py"
    rec.write_text("#!%s\nimport json, sys\njson.dump(sys.argv[1:], open(%r, 'w'))\n"
                   % (sys.executable, str(out)))
    rec.chmod(0o755)
    monkeypatch.setenv("PR_REVISE_WATCHER_NOTIFY", str(rec))
    monkeypatch.setenv("PR_REVISE_WATCHER_ALERTER", "")
    monkeypatch.setenv("PR_REVISE_WATCHER_CMUX", "/nonexistent/cmux")
    poll.default_notifier("PR #7 ready to merge", "acme/widgets", "https://example/pr/7")
    args = json.loads(out.read_text())
    assert args[args.index("--title") + 1] == "PR #7 ready to merge"
    assert args[args.index("--message") + 1] == "acme/widgets"
    assert args[args.index("--group") + 1] == "pr-revise-ready"
    assert "--execute" in args


def test_default_notifier_is_sticky_when_alerter_is_installed(monkeypatch):
    """Ready to merge must stay on screen like a Review Queue banner, so it goes through alerter."""
    import alert_kit
    launched = []
    monkeypatch.setenv("PR_REVISE_WATCHER_ALERTER", "/x/alerter")
    monkeypatch.setenv("PR_REVISE_WATCHER_CMUX", "/nonexistent/cmux")
    monkeypatch.setattr(alert_kit, "find_workspace", lambda spec: None)
    monkeypatch.setattr(alert_kit.subprocess, "Popen", lambda args, **kw: launched.append(args))
    poll.default_notifier("PR #7 ready to merge", "acme/widgets", "https://example/pr/7")
    assert len(launched) == 1
    assert launched[0][1].endswith("pr-revise-watcher/banner_actions.py")
    assert launched[0][launched[0].index("--title") + 1] == "PR #7 ready to merge"


def test_gh_timeout_is_reported_by_poll_and_main(env, tmp_path, monkeypatch, capsys):
    stub = tmp_path / "gh_hang.sh"
    stub.write_text("#!/bin/sh\nsleep 5\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PR_REVISE_WATCHER_GH", str(stub))
    monkeypatch.setattr(poll.collect.config, "GH_TIMEOUT_SECONDS", 0.2)
    with pytest.raises(RuntimeError, match="timed out"):
        poll.poll(now=T0)
    assert poll.main([]) == 1
    assert "timed out" in capsys.readouterr().err


# --- updatedAt skip ---------------------------------------------------------------------

def _stamp(env, updated_at, decision=None):
    env.fx["prs"][0]["updatedAt"] = updated_at
    env.fx["prs"][0]["reviewDecision"] = decision


def _fetch_count(env, monkeypatch, tmp_path, now):
    log = tmp_path / "calls.log"
    monkeypatch.setenv("PR_REVISE_FAKE_LOG", str(log))
    if log.exists():
        log.unlink()
    d = env.tick(now)
    ops = log.read_text().split() if log.exists() else []
    return d, ops


def test_unchanged_updated_at_skips_the_pr_reads(env, monkeypatch, tmp_path):
    env.pr()
    _stamp(env, "2026-01-01T00:00:00Z")
    _, ops = _fetch_count(env, monkeypatch, tmp_path, T0)
    assert "PrReviseThreads" in ops
    d, ops = _fetch_count(env, monkeypatch, tmp_path, T0 + 60)
    assert ops == ["PrRevisePrs"]  # only the list call; no per-PR reads
    assert d[KEY]["decision"] == "none" and d[KEY]["reason"] == "no-new-signal"


def test_moved_updated_at_refetches_and_sees_new_signal(env, monkeypatch, tmp_path):
    env.pr()
    _stamp(env, "2026-01-01T00:00:00Z")
    env.tick(T0)
    env.pr(comments=[comment("C1", "please fix", user("alice"))])
    _stamp(env, "2026-01-01T00:05:00Z")
    d, ops = _fetch_count(env, monkeypatch, tmp_path, T0 + 60)
    assert "PrReviseComments" in ops
    assert d[KEY]["decision"] == "start"


def test_review_decision_change_refetches(env, monkeypatch, tmp_path):
    env.pr()
    _stamp(env, "2026-01-01T00:00:00Z")
    env.tick(T0)
    _stamp(env, "2026-01-01T00:00:00Z", "APPROVED")
    _, ops = _fetch_count(env, monkeypatch, tmp_path, T0 + 60)
    assert "PrReviseThreads" in ops


def test_skip_is_bounded_by_full_refresh_age(env, monkeypatch, tmp_path):
    env.pr()
    _stamp(env, "2026-01-01T00:00:00Z")
    env.tick(T0)
    _, ops = _fetch_count(env, monkeypatch, tmp_path, T0 + poll.FULL_REFRESH_SECONDS + 1)
    assert "PrReviseThreads" in ops


def test_pending_inline_is_never_skipped_so_quiet_clock_fires(env):
    env.pr(threads=[thread("T1", [comment("C1", "nit", user("alice"))])])
    _stamp(env, "2026-01-01T00:00:00Z")
    assert env.tick(T0)[KEY]["decision"] == "wait"
    d = env.tick(T0 + QUIET + 1)[KEY]
    assert d["decision"] == "start" and d["reason"] == "inline-quiet"


def test_missing_updated_at_never_skips(env, monkeypatch, tmp_path):
    env.pr()
    env.tick(T0)
    _, ops = _fetch_count(env, monkeypatch, tmp_path, T0 + 60)
    assert "PrReviseThreads" in ops


def test_old_state_without_new_fields_loads(env):
    env.pr()
    _stamp(env, "2026-01-01T00:00:00Z")
    poll.save_state({KEY: {"seen": [], "pending": [], "clock": None}})
    assert env.tick(T0)[KEY]["decision"] == "none"


def test_skipped_ready_pr_stays_ready(env):
    env.pr(reviews=[review("R1", "APPROVED", "", user("alice"))])
    _stamp(env, "2026-01-01T00:00:00Z", "APPROVED")
    assert env.tick(T0)[KEY]["decision"] == "ready"
    assert env.tick(T0 + 60)[KEY]["decision"] == "ready"


# --- state cleanup ----------------------------------------------------------------------

def _state():
    return json.loads(Path(poll.state_path()).read_text())


def test_closed_pr_keys_are_dropped_after_a_good_list(env):
    env.pr(1, reviews=[review("R1", "CHANGES_REQUESTED", "", user("alice"))])
    env.pr(2)
    _stamp(env, "2026-01-01T00:00:00Z")
    env.tick(T0)
    assert set(_state()) == {KEY, REPO + "#2"}
    env.fx["prs"] = [p for p in env.fx["prs"] if p["number"] != 1]
    env.tick(T0 + 60)
    assert set(_state()) == {REPO + "#2"}


def test_failed_list_call_never_wipes_state(env, tmp_path, monkeypatch):
    env.pr(1, reviews=[review("R1", "CHANGES_REQUESTED", "", user("alice"))])
    env.tick(T0)
    before = _state()
    stub = tmp_path / "gh_hang.sh"
    stub.write_text("#!/bin/sh\nsleep 5\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PR_REVISE_WATCHER_GH", str(stub))
    monkeypatch.setattr(poll.collect.config, "GH_TIMEOUT_SECONDS", 0.2)
    with pytest.raises(RuntimeError):
        poll.poll(now=T0 + 60)
    assert _state() == before


def test_seen_is_trimmed_to_ids_still_present_without_resignalling(env):
    env.pr(reviews=[review("R1", "CHANGES_REQUESTED", "", user("alice")),
                    review("R2", "CHANGES_REQUESTED", "", user("alice"))])
    assert env.tick(T0)[KEY]["decision"] == "start"
    env.pr(reviews=[review("R2", "CHANGES_REQUESTED", "", user("alice"))])
    assert env.tick(T0 + 60)[KEY]["decision"] == "none"
    assert _state()[KEY]["seen"] == ["R2"]
    assert env.tick(T0 + 120)[KEY]["decision"] == "none"


def test_skipped_pr_keeps_its_seen(env):
    env.pr(reviews=[review("R1", "CHANGES_REQUESTED", "", user("alice"))])
    _stamp(env, "2026-01-01T00:00:00Z")
    env.tick(T0)
    env.pr(reviews=[])
    _stamp(env, "2026-01-01T00:00:00Z")
    env.tick(T0 + 60)  # skipped: no per-PR reads, so no fresh id list
    assert _state()[KEY]["seen"] == ["R1"]
