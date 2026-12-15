"""pr-revise watcher collect script: paginated harvest, comment ledger, rounds.

gh is replaced by tests/fixtures/pr-revise-watcher/fake_gh.py (via PR_REVISE_WATCHER_GH),
which serves a JSON fixture with real cursor pagination. The ledger lives in a tmp state
dir (PR_REVISE_WATCHER_HOME).
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

SHARED = Path(__file__).resolve().parents[2]
WATCHER = SHARED / "scripts" / "pr-revise-watcher"
FAKE_GH = Path(__file__).resolve().parent / "fixtures" / "pr-revise-watcher" / "fake_gh.py"

sys.path.insert(0, str(WATCHER))


def load(name):
    spec = importlib.util.spec_from_file_location("prw_" + name, WATCHER / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


REPO = "acme/widgets"
NUMBER = 7
PR_KEY = "acme/widgets#7"
ME = "me"


def user(login):
    return {"login": login, "__typename": "User"}


def bot(login):
    return {"login": login, "__typename": "Bot"}


def comment(cid, body, author=None, assoc="MEMBER"):
    return {"id": cid, "authorAssociation": assoc, "databaseId": abs(hash(cid)) % 10**8, "body": body,
            "url": "https://github.com/acme/widgets/pull/7#c-" + cid,
            "createdAt": "2026-11-01T00:00:00Z", "author": author or user("rev")}


def thread(tid, comments, resolved=False):
    return {"id": tid, "isResolved": resolved, "path": "src/a.py", "line": 3, "comments": comments}


@pytest.fixture
def env(tmp_path, monkeypatch):
    fixture = tmp_path / "pr.json"
    log = tmp_path / "calls.log"
    monkeypatch.setenv("PR_REVISE_WATCHER_GH", str(FAKE_GH))
    monkeypatch.setenv("PR_REVISE_FAKE_FIXTURE", str(fixture))
    monkeypatch.setenv("PR_REVISE_FAKE_LOG", str(log))
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(tmp_path / "state"))

    class Env:
        path = fixture
        calls = log

        @staticmethod
        def write(pr):
            fixture.write_text(json.dumps(pr))

        @staticmethod
        def call_ops():
            return log.read_text().split() if log.exists() else []

    return Env


def base_pr(**kw):
    pr = {"viewer": ME, "threads": [], "reviews": [], "comments": []}
    pr.update(kw)
    return pr


def run_collect():
    return load("collect").collect(REPO, NUMBER)


def ids(result):
    return sorted(i["id"] for i in result["items"])


def big_pr():
    threads = [thread("T%03d" % n, [comment("T%03d-c0" % n, "thread %d" % n)]) for n in range(150)]
    threads[0]["comments"] = [comment("T000-c%02d" % k, "reply %d" % k) for k in range(130)]
    reviews = [{"id": "R%03d" % n, "databaseId": n, "state": "COMMENT", "body": "review %d" % n,
                "url": "u", "author": user("rev")} for n in range(120)]
    comments = [comment("C%03d" % n, "pr comment %d" % n) for n in range(110)]
    return base_pr(threads=threads, reviews=reviews, comments=comments)


def test_harvest_exceeding_old_caps_returns_everything(env):
    env.write(big_pr())
    result = run_collect()
    assert result["fetched"] == {"threads": 150, "thread_comments": 279,
                                 "reviews": 120, "pr_comments": 110}
    assert len(result["items"]) == 279 + 120 + 110
    got = set(ids(result))
    assert "T149-c0" in got and "T000-c129" in got and "R119" in got and "C109" in got
    ops = env.call_ops()
    assert ops.count("PrReviseThreads") == 2  # 150 threads over 100-wide pages
    assert "PrReviseThreadComments" in ops  # thread of 130 beats the 100-wide inner page: follow-up
    assert ops.count("PrReviseReviews") == 2
    assert ops.count("PrReviseComments") == 2


def test_inner_comment_pagination_follows_cursor_for_long_thread(env):
    threads = [thread("T1", [comment("T1-c%03d" % k, "x%d" % k) for k in range(230)])]
    env.write(base_pr(threads=threads))
    result = run_collect()
    assert len([i for i in result["items"] if i["thread_id"] == "T1"]) == 230
    assert result["fetched"]["thread_comments"] == 230


def test_ledger_processes_each_comment_once_across_two_runs(env):
    env.write(big_pr())
    ledger = load("ledger")
    first = run_collect()
    assert len(first["items"]) == 279 + 120 + 110
    ledger.mark_processed(ids(first))
    second = run_collect()
    assert second["items"] == []
    assert second["counts"] == {"new": 0, "edited": 0}


def test_harvest_alone_never_marks_processed(env):
    env.write(base_pr(threads=[thread("T1", [comment("c1", "fix this")])]))
    first = run_collect()
    again = run_collect()
    assert ids(first) == ids(again) == ["c1"]
    state = json.loads((Path(os.environ["PR_REVISE_WATCHER_HOME"]) / "ledger.json").read_text())
    assert state["comments"]["c1"]["processed_fingerprint"] is None


def test_mark_processed_unknown_id_is_rejected(env):
    env.write(base_pr(threads=[thread("T1", [comment("c1", "x")])]))
    run_collect()
    with pytest.raises(KeyError):
        load("ledger").mark_processed(["never-seen"])


def test_unprocessed_ids_unchanged_when_mark_processed_fails(env):
    env.write(base_pr(threads=[thread("T1", [comment("c1", "x")])]))
    run_collect()
    with pytest.raises(KeyError):
        load("ledger").mark_processed(["c1", "never-seen"])
    assert ids(run_collect()) == ["c1"]


def test_new_comment_in_old_thread_carries_full_history(env):
    old = [comment("c1", "first", user("rev")), comment("c2", "my reply", user(ME)),
           comment("c3", "second", user("rev"))]
    env.write(base_pr(threads=[thread("T1", list(old))]))
    first = run_collect()
    load("ledger").mark_processed(ids(first))

    env.write(base_pr(threads=[thread("T1", old + [comment("c4", "still broken", user("rev"))])]))
    second = run_collect()
    assert ids(second) == ["c4"]
    item = second["items"][0]
    assert [h["id"] for h in item["thread_history"]] == ["c1", "c2", "c3", "c4"]
    assert [h["body"] for h in item["thread_history"]][:2] == ["first", "my reply"]
    assert item["status"] == "new"


def test_open_thread_with_nothing_new_is_ignored(env):
    env.write(base_pr(threads=[thread("T1", [comment("c1", "a")]),
                               thread("T2", [comment("c2", "b")])]))
    load("ledger").mark_processed(ids(run_collect()))
    env.write(base_pr(threads=[thread("T1", [comment("c1", "a")]),
                               thread("T2", [comment("c2", "b"), comment("c5", "new")])]))
    assert ids(run_collect()) == ["c5"]


def test_edited_comment_is_reprocessed_exactly_once(env):
    env.write(base_pr(threads=[thread("T1", [comment("c1", "v1")])]))
    ledger = load("ledger")
    ledger.mark_processed(ids(run_collect()))

    env.write(base_pr(threads=[thread("T1", [comment("c1", "v2 edited")])]))
    edited = run_collect()
    assert ids(edited) == ["c1"]
    assert edited["items"][0]["status"] == "edited"
    ledger.mark_processed(ids(edited))

    assert run_collect()["items"] == []


def test_edit_with_identical_text_does_not_reprocess(env):
    env.write(base_pr(threads=[thread("T1", [comment("c1", "same")])]))
    load("ledger").mark_processed(ids(run_collect()))
    env.write(base_pr(threads=[thread("T1", [comment("c1", "same")])]))
    assert run_collect()["items"] == []


def test_reviewer_replies_in_user_started_threads_are_present(env):
    env.write(base_pr(threads=[thread("T1", [
        comment("c1", "note to self", user(ME)),
        comment("c2", "reviewer reply", user("rev")),
        comment("c3", "bugbot reply", bot("bugbot")),
        comment("c4", "my own follow-up", user(ME)),
    ])]))
    result = run_collect()
    # The viewer's own thread starter is harvested (poll counts it as a trigger); their later
    # reply c4 is context only.
    assert ids(result) == ["c1", "c2", "c3"]
    assert [h["id"] for h in result["items"][0]["thread_history"]] == ["c1", "c2", "c3", "c4"]


def test_own_thread_starter_harvested_but_own_reply_in_others_thread_is_not(env):
    env.write(base_pr(threads=[
        thread("T1", [comment("c1", "please rename this", user(ME))]),
        thread("T2", [comment("c2", "reviewer note"), comment("c3", "my reply", user(ME))]),
    ]))
    result = run_collect()
    assert ids(result) == ["c1", "c2"]
    assert next(i for i in result["items"] if i["id"] == "c1")["author"] == ME


def test_own_comments_bots_and_resolved_threads_filtered(env):
    env.write(base_pr(
        threads=[thread("T1", [comment("c1", "keep")]),
                 thread("T2", [comment("c2", "resolved")], resolved=True)],
        reviews=[{"id": "R1", "databaseId": 1, "state": "APPROVE", "body": "", "url": "u", "author": user("rev")},
                 {"id": "R2", "databaseId": 2, "state": "COMMENT", "body": "bot summary", "url": "u", "author": bot("cr")},
                 {"id": "R3", "databaseId": 3, "state": "CHANGES_REQUESTED", "body": "please fix", "url": "u", "author": user("rev")}],
        comments=[comment("C1", "mine", user(ME)), comment("C2", "bot ci", bot("codecov")),
                  comment("C3", "human", user("rev"))]))
    result = run_collect()
    assert ids(result) == ["C3", "R3", "c1"]
    kinds = {i["id"]: i["kind"] for i in result["items"]}
    assert kinds == {"C3": "pr-comment", "R3": "review", "c1": "inline"}
    review = next(i for i in result["items"] if i["id"] == "R3")
    assert review["state"] == "CHANGES_REQUESTED"


def test_round_two_stacks_on_round_one(env):
    env.write(base_pr(threads=[thread("T1", [comment("c1", "a")])]))
    ledger = load("ledger")
    r1 = run_collect()
    assert r1["round"] == 1 and r1["stacks_on_round"] is None and r1["prior_round_ids"] == []
    # A second harvest before processing stays in round 1.
    assert run_collect()["round"] == 1
    ledger.mark_processed(ids(r1))

    env.write(base_pr(threads=[thread("T1", [comment("c1", "a"), comment("c2", "b")])]))
    r2 = run_collect()
    assert r2["round"] == 2
    assert r2["stacks_on_round"] == 1
    assert r2["prior_round_ids"] == ["c1"]
    ledger.mark_processed(ids(r2))

    env.write(base_pr(threads=[thread("T1", [comment("c1", "a"), comment("c2", "b"), comment("c3", "c")])]))
    r3 = run_collect()
    assert r3["round"] == 3 and r3["stacks_on_round"] == 2
    assert r3["prior_round_ids"] == ["c1", "c2"]


def test_ledger_is_per_pr_for_rounds(env):
    env.write(base_pr(threads=[thread("T1", [comment("c1", "a")])]))
    ledger = load("ledger")
    ledger.mark_processed(ids(run_collect()))
    other = load("collect").collect("acme/other", 9)
    assert other["round"] == 1


def test_gh_failure_raises(env, tmp_path, monkeypatch):
    stub = tmp_path / "gh_fail.sh"
    stub.write_text("#!/bin/sh\necho boom >&2\nexit 1\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PR_REVISE_WATCHER_GH", str(stub))
    with pytest.raises(RuntimeError):
        run_collect()


def test_gh_timeout_raises_runtime_error(env, tmp_path, monkeypatch):
    stub = tmp_path / "gh_hang.sh"
    stub.write_text("#!/bin/sh\nsleep 5\n")
    stub.chmod(0o755)
    monkeypatch.setenv("PR_REVISE_WATCHER_GH", str(stub))
    collect = load("collect")
    monkeypatch.setattr(collect.config, "GH_TIMEOUT_SECONDS", 0.2)
    with pytest.raises(RuntimeError, match="timed out"):
        collect.gh_graphql("query", {})


def test_graphql_errors_raise(env, tmp_path, monkeypatch):
    stub = tmp_path / "gh_err.sh"
    stub.write_text('#!/bin/sh\necho \'{"errors":[{"message":"Resource not accessible by integration"}]}\'\n')
    stub.chmod(0o755)
    monkeypatch.setenv("PR_REVISE_WATCHER_GH", str(stub))
    with pytest.raises(RuntimeError, match="Resource not accessible"):
        run_collect()


def test_cli_prints_json(env, capsys):
    env.write(base_pr(threads=[thread("T1", [comment("c1", "a")])]))
    rc = load("collect").main([REPO, str(NUMBER)])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["pr"] == PR_KEY and ids(out) == ["c1"]


def test_ledger_cli_mark_processed(env, capsys):
    env.write(base_pr(threads=[thread("T1", [comment("c1", "a")])]))
    run_collect()
    assert load("ledger").main(["mark-processed", "c1"]) == 0
    assert run_collect()["items"] == []


def _pr_with(c):
    return {"viewer": ME, "threads": [{"id": "t1", "isResolved": False, "path": "a", "line": 1,
                                       "comments": [c]}], "reviews": [], "comments": []}


@pytest.mark.parametrize("assoc", ["OWNER", "MEMBER", "COLLABORATOR"])
def test_trusted_association_is_trusted(assoc):
    mod = load("collect")
    (item,) = mod.candidates(_pr_with(comment("a", "x", assoc=assoc)))
    assert item["trusted"] is True and "untrusted_reason" not in item


@pytest.mark.parametrize("assoc", ["CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "NONE", "MANNEQUIN"])
def test_untrusted_association_stays_visible_with_reason(assoc):
    mod = load("collect")
    (item,) = mod.candidates(_pr_with(comment("a", "x", assoc=assoc)))
    assert item["trusted"] is False and assoc in item["untrusted_reason"]


def test_missing_association_fails_closed():
    mod = load("collect")
    c = comment("a", "x")
    del c["authorAssociation"]
    (item,) = mod.candidates(_pr_with(c))
    assert item["trusted"] is False and "missing" in item["untrusted_reason"]


def test_non_allowlisted_bot_is_untrusted():
    mod = load("collect")
    (item,) = mod.candidates(_pr_with(comment("a", "x", author=bot("ci-bot"), assoc="MEMBER")))
    assert item["trusted"] is False and "allowlist" in item["untrusted_reason"]


def test_allowlisted_bot_is_trusted(monkeypatch):
    mod = load("collect")
    monkeypatch.setattr(mod.config, "TRUSTED_BOT_LOGINS", ("ci-bot",))
    (item,) = mod.candidates(_pr_with(comment("a", "x", author=bot("ci-bot"), assoc="NONE")))
    assert item["trusted"] is True


def test_viewer_is_always_trusted():
    mod = load("collect")
    (item,) = mod.candidates(_pr_with(comment("a", "x", author=user(ME), assoc="NONE")))
    assert item["trusted"] is True


def test_graphql_selects_author_association_for_every_comment_kind():
    mod = load("collect")
    for q in (mod.Q_THREADS, mod.Q_THREAD_COMMENTS, mod.Q_REVIEWS, mod.Q_COMMENTS):
        assert "authorAssociation" in q
