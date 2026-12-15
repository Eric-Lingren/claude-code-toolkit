"""Revise Queue approval states: approved with nothing to change, changes without approval,
and changes on an approved PR. Covers the row, the banner text and how approval reaches the row."""
import json
import pathlib
import sys
from datetime import datetime, timezone

import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "pr-revise-watcher"))

import alerts  # noqa: E402
import config  # noqa: E402
import runs_view  # noqa: E402
import watcher  # noqa: E402

KEY = "Org/Repo#7"
NOW = datetime(2026, 11, 6, tzinfo=timezone.utc)


def rec(**kw):
    return dict({"pr": 7, "repo": "Org/Repo", "state": "done", "next_ids": [], "request_id": "run-1",
                 "title": "Widgets"}, **kw)


@pytest.fixture
def piles(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "RUNS_DIR", str(tmp_path))
    run = tmp_path / "run-1"
    run.mkdir()
    (run / "run.json").write_text(json.dumps({"piles": {"fix": 2, "ask": 1, "ignore": 0}}))
    return run


@pytest.fixture(autouse=True)
def banners(monkeypatch):
    sent, keys = [], set()

    def banner_once(kind, key, title, message):  # same one-per-(kind, key) rule as the real one
        if (kind, key) not in keys:
            keys.add((kind, key))
            sent.append((kind, title, message))

    monkeypatch.setattr(alerts, "banner_once", banner_once)
    return sent


def shown(r, ready=()):
    return runs_view.rows({KEY: r}, set(ready), NOW)


def test_approved_with_nothing_to_change_shows_approved():
    rows = shown(rec(approved=True))
    assert rows[0]["state"] == "approved" and "pick" not in rows[0]
    assert runs_view.result(rows[0]) == "no changes to make"


def test_changes_without_approval_show_only_the_piles(piles):
    rows = shown(rec(), ready=[KEY])
    assert rows[0]["state"] == "ready" and rows[0]["pick"] == 1
    assert runs_view.result(rows[0]) == "2 fix · 1 ask · 0 drop"


def test_changes_on_an_approved_pr_stay_ready_and_lead_with_approved(piles):
    rows = shown(rec(approved=True), ready=[KEY])
    assert rows[0]["state"] == "ready" and rows[0]["pick"] == 1
    assert runs_view.result(rows[0]) == "approved · 2 fix · 1 ask · 0 drop"


def test_running_on_an_approved_pr_says_so():
    rows = shown(rec(state="running", approved=True, next_ids=["c1"]))
    assert runs_view.result(rows[0]) == "approved · +1 new"


def test_not_approved_and_nothing_waiting_stays_hidden():
    assert shown(rec()) == []


def test_approved_rows_do_not_tell_you_to_wait():
    text = runs_view.render(shown(rec(approved=True)))
    assert runs_view.HINT_WAIT not in text and "approved" in text


@pytest.mark.parametrize("piles_in,approved,want", [
    ({"fix": 1}, True, "PR 7 approved: 1 fix, 0 need you, 0 dropped"),
    ({"fix": 1}, False, "PR 7: 1 fix, 0 need you, 0 dropped"),
])
def test_banner_text(piles_in, approved, want):
    assert alerts.summary_text(7, piles_in, approved) == want


def decision(**kw):
    return dict({"pr": KEY, "decision": "none", "ids": []}, **kw)


def test_approval_reaches_an_existing_row():
    state = {"prs": {KEY: rec()}}
    watcher.note_approvals(state, [decision(review_decision="APPROVED")], False)
    assert state["prs"][KEY]["approved"] is True


def test_dismissed_approval_clears_the_row():
    state = {"prs": {KEY: rec(approved=True)}}
    watcher.note_approvals(state, [decision(review_decision="REVIEW_REQUIRED")], False)
    assert state["prs"][KEY]["approved"] is False


def test_merged_pr_leaves_the_queue():
    state = {"prs": {KEY: rec(approved=True)}}
    watcher.note_approvals(state, [], False)
    assert shown(state["prs"][KEY]) == []


def test_approved_pr_with_no_run_gets_a_row():
    state = {"prs": {}}
    watcher.note_approvals(state, [decision(decision="ready", review_decision="APPROVED", title="Widgets",
                                            reviewers=["riley"])], False)
    new = state["prs"][KEY]
    assert (new["repo"], new["pr"], new["title"], new["reviewers"]) == ("Org/Repo", 7, "Widgets", ["riley"])
    assert shown(new)[0]["state"] == "approved"


def test_comment_on_the_quiet_clock_is_not_nothing_to_change():
    state = {"prs": {KEY: rec()}}
    watcher.note_approvals(state, [decision(decision="wait", review_decision="APPROVED")], False)
    assert shown(state["prs"][KEY]) == []


def test_dry_run_changes_nothing(banners):
    state = {"prs": {}}
    watcher.note_approvals(state, [decision(review_decision="APPROVED")], True)
    assert state == {"prs": {}} and banners == []


def test_pr_turning_approved_sends_one_banner(banners):
    state = {"prs": {KEY: rec()}}
    approved = decision(review_decision="APPROVED")
    watcher.note_approvals(state, [approved], False)
    watcher.note_approvals(state, [approved], False)
    assert banners == [("approved", "PR #7 approved", "Widgets")]


def test_new_row_for_an_approved_pr_sends_a_banner(banners):
    state = {"prs": {}}
    watcher.note_approvals(state, [decision(review_decision="APPROVED", title="Widgets")], False)
    assert banners == [("approved", "PR #7 approved", "Widgets")]


def test_approval_on_open_threads_is_not_silent(banners):
    state = {"prs": {KEY: rec()}}
    watcher.note_approvals(state, [decision(decision="none", review_decision="APPROVED")], False)
    assert len(banners) == 1


def test_ready_to_merge_banner_is_not_doubled(banners):
    state = {"prs": {KEY: rec()}}
    watcher.note_approvals(state, [decision(decision="ready", review_decision="APPROVED", notified=True)], False)
    assert banners == [] and state["prs"][KEY]["approved"] is True


def test_approval_with_a_run_starting_sends_no_banner(banners):
    state = {"prs": {KEY: rec()}}
    watcher.note_approvals(state, [decision(decision="start", review_decision="APPROVED")], False)
    watcher.note_approvals(state, [decision(decision="none", review_decision="APPROVED")], False)
    assert banners == [] and state["prs"][KEY]["approved"] is True


def test_reapproval_after_a_dismissal_sends_no_second_banner(banners):
    state = {"prs": {KEY: rec()}}
    watcher.note_approvals(state, [decision(review_decision="APPROVED")], False)
    watcher.note_approvals(state, [decision(review_decision="REVIEW_REQUIRED")], False)
    watcher.note_approvals(state, [decision(review_decision="APPROVED")], False)
    assert len(banners) == 1


def test_quiet_clock_comment_sends_no_approval_banner(banners):
    state = {"prs": {KEY: rec()}}
    watcher.note_approvals(state, [decision(decision="wait", review_decision="APPROVED")], False)
    assert banners == []
