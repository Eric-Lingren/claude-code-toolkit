"""Tests for review_session.py, the state driver of the live /pr-revise review.

Scripted answers drive the real CLI (subprocess) over a packet built in a temp state dir. No model,
no network; git is real in a temp repo. Nothing here pushes or posts.
"""
import json
import os
import pathlib
import subprocess
import sys

import pytest

SHARED = pathlib.Path(__file__).resolve().parents[2]
WATCHER = SHARED / "scripts" / "pr-revise-watcher"
SCRIPT = WATCHER / "review_session.py"
TASK_SCHEMA = SHARED / "contracts" / "task-schema.json"
VALIDATE = SHARED / "scripts" / "shared" / "validate-schema.sh"
REPO, PR = "o/r", 7

LEARNING_STUB = """#!/usr/bin/env python3
import os, sys
with open(os.environ["STUB_OUT"], "a") as fh:
    fh.write(sys.stdin.read().replace("\\n", " ") + "\\n")
"""


def g(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def record(cid, pile, author="rev", draft="Because the cache is keyed per user.", **kw):
    r = {"comment_id": cid, "author": author, "comment": f"comment text for {cid}", "pile": pile,
         "facts": {"code_confirms_comment": True, "user_instruction": False},
         "evidence": [f"evidence for {cid}"], "rule_id": "r1", "rules_version": "1.0.0",
         "draft_reply": draft}
    r.update(kw)
    return r


def item(cid, kind="inline", n=1):
    it = {"id": cid, "database_id": 100 + n, "kind": kind, "author": "rev",
          "url": f"https://github.com/o/r/pull/7#discussion_r{100 + n}", "status": "new", "body": "x"}
    if kind == "inline":
        it.update(thread_id=f"PRRT_{cid}", path="src/a.py", line=3)
    return it


class Env:
    def __init__(self, tmp):
        self.home = tmp / "home"
        self.wt = tmp / "wt"
        self.tmp = tmp
        self.out = tmp / "learn.txt"
        stub = tmp / "stub.py"
        stub.write_text(LEARNING_STUB)
        self.env = dict(os.environ, PR_REVISE_WATCHER_HOME=str(self.home), PR_REVISE_LOG_LEARNING=str(stub),
                        STUB_OUT=str(self.out))
        self.wt.mkdir()
        g(self.wt, "init", "-q", "-b", "feat")
        g(self.wt, "config", "user.email", "t@t")
        g(self.wt, "config", "user.name", "t")
        (self.wt / "a.txt").write_text("a\n")
        g(self.wt, "add", ".")
        g(self.wt, "commit", "-q", "-m", "init")
        self.entries = []

    def commit(self, name, text):
        (self.wt / name).write_text(text)
        g(self.wt, "add", ".")
        g(self.wt, "commit", "-q", "-m", f"fix {name}")
        return g(self.wt, "rev-parse", "HEAD")

    def packet(self, rnd, records, commits=(), run_status="done", failures=(), watcher=False):
        """watcher=True: a watcher run's layout, pipeline files under <rid>/out/ and only the
        supervision run.json (pid) at <rid>/."""
        top = self.home / "runs" / f"o__r-7-r{rnd}"
        d = top / "out" if watcher else top
        d.mkdir(parents=True)
        if watcher:
            (top / "run.json").write_text(json.dumps({"pid": 1, "started_epoch": 0}))
        pk = {"pr": f"{REPO}#{PR}", "round": rnd, "review_state": "unreviewed", "records": records}
        (d / "packet.json").write_text(json.dumps(pk))
        items = [item(r["comment_id"], n=i + rnd * 10) for i, r in enumerate(records)]
        (d / "collect.json").write_text(json.dumps({"pr": f"{REPO}#{PR}", "round": rnd, "items": items}))
        run = {"run_id": "x", "repo": REPO, "pr": PR, "round": rnd, "status": run_status,
               "started": f"2026-01-0{rnd}T00:00:00", "packet_path": str(d / "packet.json"),
               "failures": list(failures), "fixes": {"status": "done", "commits": list(commits)}}
        (d / "run.json").write_text(json.dumps(run))
        self.entries.append({"repo": REPO, "pr": PR, "branch": "feat", "round": rnd,
                             "review_state": "unreviewed", "collect_sha256": self.sha(d / "collect.json")})
        (self.home / "packet-index.json").write_text(json.dumps({"entries": self.entries}))
        return d

    @staticmethod
    def sha(path):
        import hashlib
        return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()

    def rehash(self, rnd=1):
        """Record the current collect.json as the watcher's harvest (a legitimate edit)."""
        for e in self.entries:
            if e["round"] == rnd:
                e["collect_sha256"] = self.sha(self.home / "runs" / f"o__r-7-r{rnd}" / "collect.json")
        (self.home / "packet-index.json").write_text(json.dumps({"entries": self.entries}))

    def run(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), "--repo", REPO, "--pr", str(PR),
                               "--worktree", str(self.wt), *args],
                              capture_output=True, text=True, env=self.env)

    def ok(self, *args):
        r = self.run(*args)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    def refused(self, *args):
        r = self.run(*args)
        assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
        return r.stderr

    def decisions(self):
        p = self.home / "decision-log.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def index_state(self, rnd=1):
        return [e for e in json.loads((self.home / "packet-index.json").read_text())["entries"]
                if e["round"] == rnd][0]["review_state"]

    def pause_auto_fix(self):
        subprocess.run([sys.executable, str(WATCHER / "switch.py"), "pause", "--repo", REPO, "--piece",
                        "auto_fix", "--reason", "test"], env=self.env, check=True, capture_output=True)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def basic(env):
    sha = env.commit("f1.txt", "one\n")
    recs = [record("F1", "fix"), record("A1", "ask"), record("I1", "ignore", draft="ok thanks"),
            record("A2", "ask")]
    env.packet(1, recs, commits=[{"comment_id": "F1", "sha": sha}])
    env.sha = sha
    return env


def walk_to_final(e, answers=None):
    answers = answers or {}
    while True:
        nxt = e.ok("next")
        if nxt["stage"] == "item":
            cid = nxt["item"]["comment_id"]
            default = "keep" if nxt["item"]["pile"] == "ask" else "fix"
            e.ok("answer", cid, answers.get(cid, default))
        elif nxt["stage"] == "dropped":
            e.ok("dropped-done")
        else:
            return


# --- finished packet goes straight to review -----------------------------------------------------


def test_finished_packet_goes_straight_to_review(basic):
    st = basic.ok("status")
    assert st["action"] == "review" and st["rounds"] == [1]
    assert st["overview"]["authors"] == ["rev"]
    assert st["overview"]["rounds"][0]["piles"] == {"ask": 2, "fix": 1, "ignore": 1}
    # status created no new run: nothing was re-run
    assert sorted(p.name for p in (basic.home / "runs").iterdir()) == ["o__r-7-r1"]


def test_watcher_run_layout_goes_straight_to_review(env):
    env.packet(1, [record("A1", "ask")], watcher=True)
    st = env.ok("status")
    assert st["action"] == "review" and st["rounds"] == [1]
    env.ok("answer", "A1", "keep")
    env.ok("dropped-done")
    env.ok("final")
    env.ok("confirm")
    assert (env.home / "runs" / "o__r-7-r1" / "out" / "relay-tasks.json").exists()


def _run_index(e):
    return e.home / "review-sessions" / "run-index.json"


def test_run_index_is_built_and_used_for_discovery(basic):
    assert basic.ok("status")["action"] == "review"
    idx = json.loads(_run_index(basic).read_text())
    assert idx["runs"]["o__r-7-r1"]["status"] == "done"
    # an unrelated corrupt run.json is parsed once, then cached as unusable
    bad = basic.home / "runs" / "zz-bad"
    bad.mkdir()
    (bad / "run.json").write_text("{not json")
    assert basic.ok("status")["action"] == "review"
    assert "sig" in json.loads(_run_index(basic).read_text())["runs"]["zz-bad"]


@pytest.mark.parametrize("junk", ["{not json", "[]", '{"runs": 5}', '{"runs": {"o__r-7-r1": 3}}'])
def test_corrupt_run_index_is_ignored_and_rebuilt(basic, junk):
    basic.ok("status")
    _run_index(basic).write_text(junk)
    assert basic.ok("status")["action"] == "review"
    assert json.loads(_run_index(basic).read_text())["runs"]["o__r-7-r1"]["status"] == "done"


def test_stale_run_index_entry_is_reparsed(basic):
    basic.ok("status")
    rj = basic.home / "runs" / "o__r-7-r1" / "run.json"
    run = json.loads(rj.read_text())
    run["status"] = "failed"
    rj.write_text(json.dumps(run) + " ")  # new size: signature differs from the cached entry
    assert basic.ok("status")["action"] == "run_pipeline"


def test_no_packet_says_run_pipeline(env):
    st = env.ok("status")
    assert st["action"] == "run_pipeline" and "pipeline.py run" in st["command"]


def test_unfinished_run_is_not_reviewable(env):
    env.packet(1, [record("A1", "ask")], run_status="failed")
    assert env.ok("status")["action"] == "run_pipeline"


def test_reviewed_packet_needs_a_new_run(basic):
    (basic.home / "packet-index.json").write_text(json.dumps({"entries": [
        {"repo": REPO, "pr": PR, "branch": "feat", "round": 1, "review_state": "reviewed"}]}))
    assert basic.ok("status")["action"] == "run_pipeline"


def test_overview_carries_warnings(env):
    env.packet(1, [record("A1", "ask")], failures=[{"step": "scope", "error": "boom"}])
    w = env.ok("status")["overview"]["warnings"]
    assert any("scope failed" in x and "boom" in x for x in w)


# --- fixes come first: a promised change posts only with its commit --------------------------------


PROMISE = "Fixing by renaming the helper."


@pytest.fixture
def promised(env):
    env.packet(1, [record("A1", "ask", draft=PROMISE)])
    return env


def fix_commit(e):
    return e.commit("promised.txt", "the change\n")


@pytest.mark.parametrize("body,promises", [
    ("Yep, agreed. I'll remove the `pyright: ignore` lines and fix the underlying types instead.", True),
    ("Good catch. Fixing by comparing answered vs. required counts in the company-specific branch.", True),
    ("Will do, I will rename them.", True),
    ("Yep, will fix this.", True),
    ("Going to move it.", True),
    ("Keeping it in a leaf module avoids a circular import, so I'd leave it as its own file.", False),
    ("Agreed, removed it. The behavior tests cover the counts.", False),
    ("Not opposed. What does `sections.py` gain us? Happy to move it if so.", False),
    ("I'll leave it as it is, the helper is shared.", False),
    ("I'll keep this one.", False),
    ("Moving it would create a cycle.", False),
])
def test_promises_work(monkeypatch, body, promises):
    monkeypatch.syspath_prepend(str(WATCHER))
    import reply_check
    assert reply_check.promises_work(body) is promises


def test_keep_is_refused_on_a_reply_that_promises_work(promised):
    assert "promises a change" in promised.refused("answer", "A1", "keep")
    assert promised.ok("next")["item"]["promises_work"]


def test_keep_is_allowed_after_rewording_the_promise(promised):
    assert promised.ok("answer", "A1", "keep", "--reply", "Leaving it as it is, the helper is shared.")["ok"]


def test_ask_fix_waits_for_a_commit_then_posts_with_the_link(promised):
    assert promised.ok("answer", "A1", "fix")["needs_build_code"]
    promised.ok("dropped-done")
    assert any("not applied yet" in b for b in promised.ok("final")["blockers"])
    tasks = json.load(open(promised.ok("fix-tasks")["task_file"]))["tasks"]
    assert PROMISE in tasks[0]["description"]
    sha = fix_commit(promised)
    promised.ok("fix-done", "A1", "--sha", sha)
    final = promised.ok("final")
    assert final["ready"] and final["replies"][0]["fix_commit"] == sha
    assert [c["sha"] for c in final["fix_commits"]] == [sha]


def test_ask_fix_reply_is_blocked_on_its_code_task_for_the_commit_link(promised):
    promised.ok("answer", "A1", "fix")
    promised.ok("dropped-done")
    sha = fix_commit(promised)
    promised.ok("fix-done", "A1", "--sha", sha)
    promised.ok("final")
    done = promised.ok("confirm")
    tasks = json.load(open(done["task_file"]))["tasks"]
    code = next(t for t in tasks if t["task_type"] == "code")
    reply = next(t for t in tasks if t["task_type"] == "reply")
    assert code["commit"] == sha and code["status"] == "done"
    assert reply["blocked_by"] == [code["id"]]


def test_edited_promise_after_keep_blocks_final(env):
    env.packet(1, [record("A1", "ask", draft="Leaving it as it is.")])
    env.ok("answer", "A1", "keep")
    env.ok("dropped-done")
    assert env.ok("final")["ready"]
    env.ok("edit-reply", "A1", PROMISE)
    assert any("promises a change" in b for b in env.ok("final")["blockers"])
    assert "blocked" in env.refused("confirm")


def test_switch_to_fix_turns_a_logged_keep_into_an_approved_fix(env):
    env.packet(1, [record("A1", "ask", draft="Leaving it as it is.")])
    env.ok("answer", "A1", "keep")
    env.ok("dropped-done")
    env.ok("final")
    assert env.ok("switch-to-fix", "A1")["needs_build_code"]
    assert "final" in env.refused("confirm")
    assert any("not applied yet" in b for b in env.ok("final")["blockers"])
    sha = env.commit("switched.txt", "the change\n")
    env.ok("fix-done", "A1", "--sha", sha)
    final = env.ok("final")
    assert final["ready"] and final["replies"][0]["fix_commit"] == sha


def test_switch_to_fix_needs_a_keep_answer(promised):
    assert "no keep answer" in promised.refused("switch-to-fix", "A1")


# --- display text: every question can be shown without the model composing it ----------------------


def test_item_display_carries_what_the_user_must_read(basic):
    nxt = basic.ok("next")
    it, shown = nxt["item"], nxt["display"]
    assert it["comment"].splitlines()[0][:40] in " ".join(shown.split())
    assert "Comment:" in shown and "Evidence:" in shown and "Draft reply:" in shown
    assert f"{nxt['remaining']} left" in shown and "Round 1:" in shown


def test_display_keeps_urls_whole(monkeypatch):
    monkeypatch.syspath_prepend(str(WATCHER))
    import review_session as rs
    url = "https://github.com/Org/Some-Long-Repo-Name/blob/feat/KEY-1-a-very-long-branch-name/app/file-name.py#L1"
    assert url in rs._fill(f"see {url} for details")


def test_dropped_display_lists_each_dropped_item(basic):
    walk = basic.ok("next")
    while walk["stage"] == "item":
        basic.ok("answer", walk["item"]["comment_id"], "keep" if walk["item"]["pile"] == "ask" else "fix")
        walk = basic.ok("next")
    assert walk["stage"] == "dropped" and "I1" in walk["display"] and "Why:" in walk["display"]


def test_final_display_shows_replies_and_blockers(basic):
    blocked = basic.ok("final")
    assert blocked["display"].startswith("BLOCKED:")
    walk_to_final(basic)
    final = basic.ok("final")
    assert not final["display"].startswith("BLOCKED:")
    assert "Replies to post" in final["display"] and "Tests:" in final["display"]
    assert final["replies"][0]["body"].split()[0] in final["display"]


# --- one at a time, Ask before Fix ---------------------------------------------------------------


def test_items_one_at_a_time_ask_before_fix(basic):
    seen = []
    for _ in range(3):
        nxt = basic.ok("next")
        assert nxt["stage"] == "item"
        it = nxt["item"]
        seen.append((it["pile"], it["comment_id"]))
        # asking again without answering returns the same single item
        assert basic.ok("next")["item"]["comment_id"] == it["comment_id"]
        basic.ok("answer", it["comment_id"], "keep" if it["pile"] == "ask" else "fix")
    assert seen == [("ask", "A1"), ("ask", "A2"), ("fix", "F1")]
    assert basic.ok("next")["stage"] == "dropped"


def test_cannot_answer_out_of_order_or_with_wrong_verb(basic):
    assert "next is A1" in basic.refused("answer", "F1", "fix")
    assert "not allowed" in basic.refused("answer", "A1", "decline")
    assert basic.decisions() == []


def test_no_accept_all_or_keep_the_rest(basic):
    for bad in ("all", "keep-rest"):
        assert basic.run("answer", "A1", bad).returncode == 2
    assert basic.decisions() == []


def test_answer_is_logged_immediately_with_override_flag(basic):
    basic.ok("answer", "A1", "keep")
    rows = basic.decisions()
    assert [(r["comment_id"], r["decision"], r["override"]) for r in rows] == [("A1", "keep", False)]
    basic.ok("answer", "A2", "drop")
    basic.ok("answer", "F1", "decline")
    rows = {r["comment_id"]: r for r in basic.decisions()}
    assert rows["F1"]["override"] is True      # Claude fix + user decline
    assert "triage_override" in basic.out.read_text()


# --- dropped list and pullback --------------------------------------------------------------------


def test_dropped_list_reasons_and_pullback_logs_decision(basic):
    for cid in ("A1", "A2", "F1"):
        basic.ok("answer", cid, "fix" if cid == "F1" else "keep")
    nxt = basic.ok("next")
    assert nxt["stage"] == "dropped"
    assert [i["comment_id"] for i in nxt["items"]] == ["I1"] and nxt["items"][0]["reason"]
    pb = basic.ok("pullback", "I1")
    assert pb["pulled_back"]["comment_id"] == "I1"
    row = [r for r in basic.decisions() if r["comment_id"] == "I1"][0]
    assert (row["pile"], row["decision"], row["override"]) == ("ignore", "keep", True)
    basic.ok("dropped-done")
    fin = basic.ok("final")
    assert "I1" in [r["comment_id"] for r in fin["replies"]]


def test_pullback_only_for_dropped_items_and_after_the_queue(basic):
    assert "Ask and Fix" in basic.refused("pullback", "I1")
    basic.ok("answer", "A1", "keep")
    assert "Ask and Fix" in basic.refused("pullback", "I1")
    basic.ok("answer", "A2", "keep")
    basic.ok("answer", "F1", "fix")
    assert "only dropped" in basic.refused("pullback", "A1")


# --- resume ---------------------------------------------------------------------------------------


def test_killed_session_resumes_at_next_unanswered(basic):
    basic.ok("answer", "A1", "keep")
    # session dies here; a fresh process resumes
    nxt = basic.ok("next")
    assert nxt["item"]["comment_id"] == "A2" and nxt["remaining"] == 2
    assert len(basic.decisions()) == 1
    assert "already answered" in basic.refused("answer", "A1", "drop")


def test_dropped_ack_survives_a_restart(basic):
    for cid, d in (("A1", "keep"), ("A2", "keep"), ("F1", "fix")):
        basic.ok("answer", cid, d)
    basic.ok("dropped-done")
    assert basic.ok("next")["stage"] == "final"


# --- rounds in order ------------------------------------------------------------------------------


def test_rounds_walked_in_order(env):
    env.packet(2, [record("B1", "ask"), record("B2", "fix")])
    env.packet(1, [record("A1", "ask"), record("A2", "fix")])
    order = []
    while True:
        nxt = env.ok("next")
        if nxt["stage"] != "item":
            break
        it = nxt["item"]
        order.append((it["round"], it["pile"], it["comment_id"]))
        env.ok("answer", it["comment_id"], "keep" if it["pile"] == "ask" else "decline")
    assert order == [(1, "ask", "A1"), (2, "ask", "B1"), (1, "fix", "A2"), (2, "fix", "B2")]


# --- final check ----------------------------------------------------------------------------------


def test_final_shows_diff_replies_tests_and_blockers(basic):
    fin_early = basic.ok("final")
    assert fin_early["ready"] is False and fin_early["blockers"]
    walk_to_final(basic)
    fin = basic.ok("final")
    assert fin["ready"] is True, fin["blockers"]
    assert "f1.txt" in fin["combined_diff"] and "+one" in fin["combined_diff"]
    assert fin["tests"] == [{"comment_id": "F1", "result": "not recorded"}]
    assert sorted(r["comment_id"] for r in fin["replies"]) == ["A1", "A2", "F1"]


def test_bad_reply_blocks_final_and_can_be_edited(env):
    env.packet(1, [record("A1", "ask", draft="Perhaps this is fine")])
    env.ok("answer", "A1", "keep")
    env.ok("dropped-done")
    fin = env.ok("final")
    assert not fin["ready"] and any("hedging" in b for b in fin["blockers"])
    assert "reply_check" in env.refused("edit-reply", "A1", "Maybe later")
    env.ok("edit-reply", "A1", "The cache is keyed per user.")
    assert env.ok("final")["replies"][0]["body"] == "The cache is keyed per user."


# --- no push or post before the single confirmation --------------------------------------------------


def test_confirm_refused_before_final_and_nothing_pushed_or_posted(basic, tmp_path):
    walk_to_final(basic)
    marker = tmp_path / "side-effects"
    fake = tmp_path / "bin"
    fake.mkdir()
    for name in ("gh", "gxpush"):
        (fake / name).write_text(f"#!/bin/sh\necho {name} >> {marker}\n")
        (fake / name).chmod(0o755)
    basic.env["PATH"] = f"{fake}:{basic.env['PATH']}"
    assert "run `final`" in basic.refused("confirm")
    basic.ok("final")
    assert basic.index_state() == "unreviewed"
    assert not marker.exists()
    assert not (basic.home / "runs" / "o__r-7-r1" / "relay-tasks.json").exists()
    out = basic.ok("confirm")
    # confirm marks reviewed and writes the hand-off, but pushes and posts nothing itself
    assert basic.index_state() == "reviewed"
    assert not marker.exists()
    assert [s["step"] for s in out["handoff"]] == ["gxpush", "relay"]


def test_confirm_refused_while_blocked(basic):
    basic.ok("answer", "A1", "keep")
    basic.ok("final")
    assert "blocked" in basic.refused("confirm")
    assert basic.index_state() == "unreviewed"


def test_confirm_reverts_declined_fix_and_is_idempotent(basic):
    walk_to_final(basic, {"F1": "decline"})
    fin = basic.ok("final")
    assert fin["will_revert"][0]["comment_id"] == "F1"
    assert "F1" not in [r["comment_id"] for r in fin["replies"]]
    out = basic.ok("confirm")
    assert out["reverted"] == ["F1"] and not (basic.wt / "f1.txt").exists()
    again = basic.ok("confirm")
    assert again["task_file"] == out["task_file"] and again["already_confirmed"] is True


def test_fix_done_rejects_non_hex_sha(paused):
    paused.ok("answer", "F1", "fix")
    for bad in ("--no-edit", "-n", "HEAD~1", "abc", "ABCDEF1", "a" * 41, "abcdef1; rm"):
        err = paused.refused("fix-done", "F1", "--sha=" + bad)
        assert "invalid commit sha" in err


def test_valid_sha_guards_the_revert_path(monkeypatch):
    monkeypatch.syspath_prepend(str(WATCHER))
    import review_session as rs
    assert rs._valid_sha("abcdef1") == "abcdef1"
    for bad in ("--no-edit", "-n", "", None, "ABCDEF1", "abc"):
        with pytest.raises(rs.Refused, match="invalid commit sha"):
            rs._valid_sha(bad)


def test_confirm_resumes_after_partial_revert_without_rereverting(env):
    f1 = env.commit("f1.txt", "one\n")
    f2 = env.commit("g.txt", "two\n")
    blocker = env.commit("f1.txt", "changed\n")  # not a fix; makes reverting F1 conflict
    env.packet(1, [record("F1", "fix"), record("F2", "fix")],
               commits=[{"comment_id": "F1", "sha": f1}, {"comment_id": "F2", "sha": f2}])
    walk_to_final(env, {"F1": "decline", "F2": "decline"})
    env.ok("final")
    assert "could not revert" in env.refused("confirm")  # F2 reverted, F1 conflicts
    assert not (env.wt / "g.txt").exists() and env.index_state() == "unreviewed"
    g(env.wt, "revert", "--no-edit", blocker)  # user clears the conflict
    out = env.ok("confirm")  # re-reverting F2 would fail; the record skips it
    assert sorted(out["reverted"]) == ["F1", "F2"]
    assert not (env.wt / "f1.txt").exists() and not (env.wt / "g.txt").exists()
    assert env.index_state() == "reviewed"


def test_relay_task_file_is_schema_valid_and_complete(basic):
    walk_to_final(basic)
    basic.ok("final")
    out = basic.ok("confirm")
    r = subprocess.run(["bash", str(VALIDATE), "--instance", str(TASK_SCHEMA), out["task_file"]],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr + r.stdout
    doc = json.loads(pathlib.Path(out["task_file"]).read_text())
    code = [t for t in doc["tasks"] if t["task_type"] == "code"]
    replies = {t["original_comment_body"]: t for t in doc["tasks"] if t["task_type"] == "reply"}
    assert len(code) == 1 and code[0]["status"] == "done" and code[0]["commit"] == basic.sha
    assert code[0]["pr"].endswith("/pull/7")
    f1 = replies["comment text for F1"]
    assert f1["blocked_by"] == [code[0]["id"]] and f1["thread_id_type"] == "graphql_node_id"
    assert f1["thread_id"] == "PRRT_F1" and f1["reply_url"].startswith("https://github.com/o/r/pull/7")
    assert replies["comment text for A1"]["blocked_by"] == []
    assert all(t["status"] == "not_started" for t in replies.values())


def test_top_level_comment_keys_on_database_id(env):
    env.packet(1, [record("A1", "ask")])
    cp = env.home / "runs" / "o__r-7-r1" / "collect.json"
    c = json.loads(cp.read_text())
    c["items"][0].update(kind="pr-comment", url="https://github.com/o/r/pull/7#issuecomment-555",
                         database_id=555)
    c["items"][0].pop("thread_id")
    cp.write_text(json.dumps(c))
    env.rehash()
    env.ok("answer", "A1", "keep")
    env.ok("dropped-done")
    env.ok("final")
    out = env.ok("confirm")
    t = json.loads(pathlib.Path(out["task_file"]).read_text())["tasks"][0]
    assert (t["thread_id"], t["thread_id_type"], t["thread_database_id"]) == ("555", "database_id", "555")


def test_tampered_collect_json_is_not_trusted(env):
    env.packet(1, [record("A1", "ask")])
    cp = env.home / "runs" / "o__r-7-r1" / "collect.json"
    c = json.loads(cp.read_text())
    c["items"][0]["url"] = "https://evil.example/x"
    cp.write_text(json.dumps(c))  # no rehash: the watcher-owned hash no longer matches
    env.ok("answer", "A1", "keep")
    env.ok("dropped-done")
    r = env.run("final")
    assert "evil.example" not in (r.stdout + r.stderr)
    assert "no comment url in collect.json" in (r.stdout + r.stderr)


# --- paused auto_fix: plan first, edits only via build-code ------------------------------------------


@pytest.fixture
def paused(env):
    env.packet(1, [record("F1", "fix", evidence=["code confirms it", "fits scope"])])
    env.pause_auto_fix()
    return env


def test_paused_fix_shows_plan_first_and_makes_no_edits(paused):
    assert "paused" in " ".join(paused.ok("status")["overview"]["warnings"])
    before = g(paused.wt, "rev-parse", "HEAD")
    it = paused.ok("next")["item"]
    assert it["fix_mode"] == "plan" and it["plan"]["applied_via"].startswith("build-code")
    assert "commit" not in it
    # no task file for build-code until the user approves
    assert "no approved Fix" in paused.refused("fix-tasks")
    paused.ok("answer", "F1", "fix")
    assert g(paused.wt, "rev-parse", "HEAD") == before and g(paused.wt, "status", "--short") == ""


def test_paused_fix_goes_through_build_code_after_approval(paused):
    ans = paused.ok("answer", "F1", "fix")
    assert ans["needs_build_code"] is True
    paused.ok("dropped-done")
    fin = paused.ok("final")
    assert not fin["ready"] and any("build-code" in b for b in fin["blockers"])
    ft = paused.ok("fix-tasks")
    assert ft["run"].startswith("build-code ")
    doc = json.loads(pathlib.Path(ft["task_file"]).read_text())
    assert doc["tasks"][0]["task_type"] == "code" and doc["tasks"][0]["status"] == "not_started"
    r = subprocess.run(["bash", str(VALIDATE), "--instance", str(TASK_SCHEMA), ft["task_file"]],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr + r.stdout
    # build-code makes the commit; the driver only records it
    sha = paused.commit("f1.txt", "via build-code\n")
    paused.ok("fix-done", "F1", "--sha", sha, "--tests", "3 passed")
    fin = paused.ok("final")
    assert fin["ready"] is True and fin["tests"] == [{"comment_id": "F1", "result": "3 passed"}]
    assert "via build-code" in fin["combined_diff"]
    out = paused.ok("confirm")
    tasks = json.loads(pathlib.Path(out["task_file"]).read_text())["tasks"]
    assert [t["commit"] for t in tasks if t["task_type"] == "code"] == [sha]


def test_paused_declined_fix_needs_no_build_code(paused):
    paused.ok("answer", "F1", "decline")
    paused.ok("dropped-done")
    assert paused.ok("final")["ready"] is True


# --- attribution-tracer in the live session ---------------------------------------------------------


def test_confirm_lists_attribution_candidates_for_kept_verified_fixes(basic):
    walk_to_final(basic)
    basic.ok("final")
    out = basic.ok("confirm")
    assert [c["comment_id"] for c in out["attribution_candidates"]] == ["F1"]
    assert out["attribution_candidates"][0]["pr_url"].endswith("/pull/7")


def test_registry_lists_pr_revise_as_attribution_tracer_consumer():
    reg = json.loads((SHARED / "agents" / "registry.json").read_text())
    agents = reg["agents"] if isinstance(reg, dict) else reg
    entry = [a for a in agents if a["name"] == "attribution-tracer"][0]
    assert "pr-revise" in entry["consumers"]


def test_skill_runs_attribution_tracer_in_the_live_session():
    text = (SHARED / "skills" / "pr-revise" / "SKILL.md").read_text()
    assert "attribution-tracer" in text and "review_session.py" in text
    assert "reply_check.py" in text


# --- check-repo ------------------------------------------------------------------------------------


def _gh_stub(env, body):
    stub = env.tmp / "gh_stub.sh"
    stub.write_text("#!/bin/sh\n" + body)
    stub.chmod(0o755)
    env.env["PR_REVISE_WATCHER_GH"] = str(stub)


def _origin(env, url):
    g(env.wt, "remote", "add", "origin", url)


@pytest.mark.parametrize("url", [
    "https://github.com/O/R.git", "git@github.com:o/r.git", "ssh://git@github.com/o/r", "https://github.com/o/r/"])
def test_check_repo_match_normalises_remote_forms(env, url):
    _gh_stub(env, "echo O/R\n")
    _origin(env, url)
    out = env.ok("check-repo")
    assert out == {"gh_repo": "o/r", "git_remote_repo": "o/r", "match": True}


def test_check_repo_mismatch_exits_1_and_names_both(env):
    _gh_stub(env, "echo o/r\n")
    _origin(env, "git@github.com:fork/r.git")
    err = env.refused("check-repo")
    assert "o/r" in err and "fork/r" in err


def test_check_repo_gh_failure_exits_1(env):
    _gh_stub(env, "echo boom >&2\nexit 1\n")
    _origin(env, "https://github.com/o/r.git")
    assert "gh lookup failed" in env.refused("check-repo")


def test_check_repo_no_origin_exits_1(env):
    _gh_stub(env, "echo o/r\n")
    assert "git remote lookup failed" in env.refused("check-repo")


def test_check_repo_refused_in_worker(env):
    _gh_stub(env, "echo o/r\n")
    _origin(env, "https://github.com/o/r.git")
    env.env["PR_REVISE_WORKER"] = "1"
    r = env.run("check-repo")
    assert r.returncode == 1 and "refused" in r.stderr


# --- demoted Fix --------------------------------------------------------------------------------


def _demoted(env, **kw):
    env.packet(1, [record("D1", "ask", draft="", demoted_fix=True, draft_stale=True, **kw),
                   record("A1", "ask")])


def test_demoted_fix_view_says_not_applied_and_offers_apply_keep_drop(env):
    _demoted(env)
    it = env.ok("next")["item"]
    assert it["comment_id"] == "D1" and it["demoted_fix"] is True
    assert "No edit was applied" in it["fix_not_applied"]
    assert set(it["allowed"]) == {"fix", "keep", "drop"}
    assert [v["rule"] for v in it["reply_violations"]] == ["stale-draft"]


def test_plain_ask_can_be_fixed_and_has_no_demoted_fields(env):
    _demoted(env)
    env.ok("answer", "D1", "keep")
    it = env.ok("next")["item"]
    assert it["comment_id"] == "A1" and set(it["allowed"]) == {"fix", "keep", "drop"}
    assert "demoted_fix" not in it and it["reply_violations"] == []
    assert "not allowed" in env.refused("answer", "A1", "decline")


def test_stale_draft_blocks_final_until_the_reply_is_replaced(env):
    env.packet(1, [record("D1", "ask", draft='Changing it to "smoke test line".', demoted_fix=True,
                          draft_stale=True), record("A1", "ask")])
    env.ok("answer", "D1", "keep")
    env.ok("answer", "A1", "keep")
    env.ok("dropped-done")
    fin = env.ok("final")
    assert not fin["ready"] and any("stale-draft" in b for b in fin["blockers"])
    env.ok("edit-reply", "D1", "Not changed in this PR; happy to do it as a follow-up.")
    assert not any("stale-draft" in b for b in env.ok("final")["blockers"])


def test_apply_on_demoted_fix_is_an_approved_fix_waiting_for_build_code(env):
    _demoted(env)
    res = env.ok("answer", "D1", "fix")
    assert res["needs_build_code"] is True and res["override"] is False
    env.ok("answer", "A1", "keep")
    env.ok("dropped-done")
    assert any("D1" in b and "not applied" in b for b in env.ok("final")["blockers"])


# --- reply after a demoted Fix is applied, saved attempts, repo lookup -----------------------------


def test_fix_on_demoted_item_makes_the_ask_reply_stale_until_rewritten(env):
    env.packet(1, [record("D1", "ask", draft="Not changing this one yet.", demoted_fix=True),
                   record("A1", "ask")])
    res = env.ok("answer", "D1", "fix")
    assert res["needs_new_reply"] is True
    env.ok("answer", "A1", "keep")
    env.ok("dropped-done")
    sha = env.commit("d.txt", "d\n")
    env.ok("fix-done", "D1", "--sha", sha)
    assert any("stale-draft" in b for b in env.ok("final")["blockers"])
    env.ok("edit-reply", "D1", "Done, changed it.")
    assert not any("stale-draft" in b for b in env.ok("final")["blockers"])


def test_edit_made_before_fix_is_stale_too(env):
    env.packet(1, [record("D1", "ask", draft="Not changing this one yet.", demoted_fix=True),
                   record("A1", "ask")])
    env.ok("edit-reply", "D1", "Still looking at it.")
    env.ok("answer", "D1", "fix")
    env.ok("answer", "A1", "keep")
    env.ok("dropped-done")
    env.ok("fix-done", "D1", "--sha", env.commit("d.txt", "d\n"))
    assert any("stale-draft" in b for b in env.ok("final")["blockers"])


def test_reply_given_with_fix_is_not_stale(env):
    env.packet(1, [record("D1", "ask", draft="Not changing this one yet.", demoted_fix=True),
                   record("A1", "ask")])
    assert env.ok("answer", "D1", "fix", "--reply", "Done, changed it.")["needs_new_reply"] is False


def test_saved_attempt_shows_in_view_and_fix_task(env):
    env.packet(1, [record("D1", "ask", draft="", demoted_fix=True, draft_stale=True,
                          failed_fix_commit="abc1234"), record("A1", "ask")])
    assert env.ok("next")["item"]["failed_fix_commit"] == "abc1234"
    env.ok("answer", "D1", "fix")
    env.ok("answer", "A1", "keep")
    doc = json.loads(pathlib.Path(env.ok("fix-tasks")["task_file"]).read_text())
    assert "git cherry-pick -n abc1234" in doc["tasks"][0]["description"]


def test_repo_is_looked_up_when_omitted(basic):
    _gh_stub(basic, f"echo {REPO}\n")
    r = subprocess.run([sys.executable, str(SCRIPT), "--pr", str(PR), "--worktree", str(basic.wt), "status"],
                       capture_output=True, text=True, env=basic.env)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout)["action"] == "review"


def test_failed_repo_lookup_is_refused(basic):
    _gh_stub(basic, "echo nope >&2; exit 1\n")
    r = subprocess.run([sys.executable, str(SCRIPT), "--pr", str(PR), "--worktree", str(basic.wt), "status"],
                       capture_output=True, text=True, env=basic.env)
    assert r.returncode == 1 and "gh repo lookup failed: nope" in r.stderr
