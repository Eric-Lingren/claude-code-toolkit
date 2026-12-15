"""pr-revise watcher ready-to-merge queue: approval-only PRs notify and queue, never run.

gh is faked (fixtures/pr-revise-watcher/fake_gh.py); the notifier is injected so no banner
ever fires; state lives in a tmp PR_REVISE_WATCHER_HOME.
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
import ready_queue  # noqa: E402

REPO = "acme/widgets"
KEY = REPO + "#1"
URL = "https://github.com/acme/widgets/pull/1"
T0 = 1_000_000.0


def user(login):
    return {"login": login, "__typename": "User"}


def review(rid, state, body, author):
    return {"id": rid, "databaseId": 1, "state": state, "body": body, "url": "u", "author": author}


def comment(cid, body, author):
    return {"id": cid, "databaseId": 1, "body": body, "url": "u", "createdAt": "t", "author": author}


class Env:
    def __init__(self, tmp_path, monkeypatch):
        self.path = tmp_path / "fx.json"
        self.fx = {"viewer": "me", "prs": [], "by_pr": {}}
        self.sent = []
        monkeypatch.setenv("PR_REVISE_WATCHER_GH", str(FAKE_GH))
        monkeypatch.setenv("PR_REVISE_FAKE_FIXTURE", str(self.path))
        monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(tmp_path / "state"))
        policy = tmp_path / "policy.json"
        policy.write_text(json.dumps({REPO: {"local_path": "/checkout/widgets"}}))
        self.policy = str(policy)
        self.checkouts = {"/checkout/widgets"}

    def pr(self, decision="APPROVED", reviews=(), comments=(), threads=(), repo=REPO, number=1):
        self.fx["prs"] = [p for p in self.fx["prs"] if p["number"] != number]
        self.fx["prs"].append({"number": number, "url": "https://github.com/%s/pull/%d" % (repo, number),
                               "reviewDecision": decision,
                               "repository": {"nameWithOwner": repo}})
        self.fx["by_pr"][str(number)] = {"reviews": list(reviews), "comments": list(comments),
                                         "threads": list(threads)}

    def merge(self, number=1):
        self.fx["prs"] = [p for p in self.fx["prs"] if p["number"] != number]

    def tick(self, now=T0):
        self.path.write_text(json.dumps(self.fx))
        return {d["pr"]: d for d in poll.poll(
            now=now, actionable=lambda item: True,
            notifier=lambda title, message, url: self.sent.append((title, message, url)),
            policy_path=self.policy, exists=lambda p: p in self.checkouts)}


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


APPROVAL = review("R1", "APPROVED", "", user("alice"))


def test_approval_only_notifies_and_queues_without_a_run(env):
    env.pr(reviews=[APPROVAL])
    d = env.tick()[KEY]
    assert d["decision"] == "ready"
    assert len(env.sent) == 1 and env.sent[0][2] == URL
    rows = ready_queue.list_rows()
    assert [(r["key"], r["url"], r["mode"]) for r in rows] == [(KEY, URL, "run")]
    env.tick(T0 + 60)
    assert len(env.sent) == 1  # one banner per readiness, not per tick


def test_row_persists_until_merge_then_removed(env):
    env.pr(reviews=[APPROVAL])
    env.tick()
    # A later comment starts a run, but the row stays while the PR is open.
    env.pr(reviews=[APPROVAL], comments=[comment("C1", "one more thing", user("bob"))])
    assert env.tick(T0 + 60)[KEY]["decision"] == "start"
    assert [r["key"] for r in ready_queue.list_rows()] == [KEY]
    env.merge()
    env.tick(T0 + 120)
    assert ready_queue.list_rows() == []


def test_two_approvals_required_one_given_is_not_ready(env):
    env.pr(decision="REVIEW_REQUIRED", reviews=[APPROVAL])
    assert env.tick()[KEY]["decision"] == "none"
    assert ready_queue.list_rows() == [] and env.sent == []
    env.pr(decision="APPROVED", reviews=[APPROVAL, review("R2", "APPROVED", "", user("bob"))])
    assert env.tick(T0 + 60)[KEY]["decision"] == "ready"
    assert len(ready_queue.list_rows()) == 1


def test_notify_only_repo_still_gets_the_row(env):
    env.checkouts = set()
    env.pr(reviews=[APPROVAL])
    assert env.tick()[KEY]["decision"] == "ready"
    assert [r["mode"] for r in ready_queue.list_rows()] == ["notify-only"]
    assert len(env.sent) == 1


def test_approval_with_open_thread_starts_a_run_not_a_row(env):
    t = {"id": "T1", "isResolved": False, "path": "a.py", "line": 1,
         "comments": [comment("C1", "nit", user("alice"))]}
    env.pr(reviews=[APPROVAL], threads=[t])
    assert env.tick()[KEY]["decision"] == "start"
    assert ready_queue.list_rows() == []


def test_eligible(tmp_path):
    pol = tmp_path / "p.json"
    pol.write_text(json.dumps({"a/b": {"local_path": "~/x"}, "c/d": {}}))
    assert ready_queue.eligible("a/b", str(pol), lambda p: True) == "run"
    assert ready_queue.eligible("a/b", str(pol), lambda p: False) == "notify-only"
    assert ready_queue.eligible("c/d", str(pol), lambda p: True) == "notify-only"
    assert ready_queue.eligible("z/z", str(pol), lambda p: True) == "notify-only"
    assert ready_queue.eligible("a/b", str(tmp_path / "missing.json"), lambda p: True) == "notify-only"
