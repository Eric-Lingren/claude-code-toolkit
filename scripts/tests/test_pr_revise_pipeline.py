"""Tests for pipeline.py: orchestration order, failure paths, packet, logging.

No model and no network: gh is a wrapper around fixtures/pr-revise-watcher/fake_gh.py (graphql) plus
canned `pr view`, `pr diff`, `issue view`, `api user`; claude is a stub that answers every agent from
a script file and counts calls per "<agent>:<comment id>".
"""
import importlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SHARED = Path(__file__).resolve().parents[2]
WATCHER = SHARED / "scripts" / "pr-revise-watcher"
FAKE_GH = Path(__file__).resolve().parent / "fixtures" / "pr-revise-watcher" / "fake_gh.py"
sys.path.insert(0, str(WATCHER))

REPO, PR = "acme/widgets", 7
DIFF = """diff --git a/src/a.py b/src/a.py
--- a/src/a.py
+++ b/src/a.py
@@ -1,2 +1,4 @@
 x = 1
+y = 2
+z = 3
 w = 4
diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ -1,1 +1,2 @@
 a: 1
+b: 2
"""
TICKET_BODY = "Add retry to the sync job"

GH_WRAPPER = """#!/usr/bin/env python3
import json, os, subprocess, sys
a = sys.argv[1:]
d = os.environ["PIPE_DIR"]
if a[:2] == ["api", "graphql"]:
    sys.exit(subprocess.call([sys.executable, os.environ["REAL_FAKE_GH"]] + a))
if a[:2] == ["pr", "view"]:
    print(open(d + "/pr_view.json").read()); sys.exit(0)
if a[:2] == ["pr", "diff"]:
    print(open(d + "/diff.txt").read()); sys.exit(0)
if a[:2] == ["issue", "view"]:
    if os.path.exists(d + "/issue_fail"):
        sys.stderr.write("issue not found"); sys.exit(1)
    print(json.dumps({"number": 5, "title": "Retry", "body": %r, "url": "http://i/5"})); sys.exit(0)
if a[:2] == ["api", "user"]:
    print("me"); sys.exit(0)
sys.stderr.write("unsupported gh " + " ".join(a)); sys.exit(2)
""" % TICKET_BODY

CLAUDE_STUB = """#!/usr/bin/env python3
import fcntl, json, os, sys
argv = sys.argv[1:]
agent = argv[argv.index("--agent") + 1]
raw = sys.stdin.read()
d = os.environ["PIPE_DIR"]
if agent == "reply-drafter":
    req = json.loads(raw); cid = req["comment"]["id"]
else:
    req = json.loads(raw.split("INPUT:\\n", 1)[1])
    cid = (req.get("comment") or (req.get("evidence_pack") or {}).get("comment") or {}).get("id")
    if cid is None and isinstance(req.get("refutations"), list):
        cid = req["evidence_pack"]["comment"]["id"]
key = agent + ":" + str(cid)
script = json.load(open(d + "/script.json"))
# comment steps run in parallel: without the lock two stubs lose each other's count
with open(d + "/calls.lock", "w") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    calls = json.load(open(d + "/calls.json")) if os.path.exists(d + "/calls.json") else {}
    n = calls.get(key, 0)
    calls[key] = n + 1
    with open(d + "/calls.json", "w") as f:
        json.dump(calls, f)
if key in script:
    resp = script[key][min(n, len(script[key]) - 1)]
elif agent == "reply-drafter":
    resp = {"reply_body": "Adding that guard in the retry path."}
elif agent == "investigator-code":
    resp = {"verdict": "VERIFIED_TRUE", "summary": "s", "evidence": [
        {"source": "code", "ref": "src/a.py#L2", "quote": "y = 2"}]}
elif agent == "pr-revise-scope":
    resp = {"answers": [
        {"fact": "fits_scope", "answer": True, "evidence": [{"quote": %r, "ref": "ticket"}]},
        {"fact": "pr_did_not_drop_or_defer", "answer": True, "evidence": [{"quote": "adds retry", "ref": "pr-description"}]},
        {"fact": "small_no_design_choice", "answer": True, "evidence": [{"quote": "please add retry", "ref": "comment"}]}]}
elif agent == "pr-revise-adversary":
    resp = {"refutations": []}
else:
    sys.stderr.write("unscripted " + key); sys.exit(3)
if isinstance(resp, dict) and "exit" in resp:
    sys.stderr.write("boom"); sys.exit(resp["exit"])
if agent == "reply-drafter":
    print(json.dumps(resp))
else:
    print(json.dumps({"type": "result", "result": resp if isinstance(resp, str) else json.dumps(resp)}))
""" % TICKET_BODY


def user(login):
    return {"login": login, "__typename": "User"}


def inline(cid, body="please add retry", path="src/a.py", line=2, author="rev"):
    return {"id": "T-" + cid, "isResolved": False, "path": path, "line": line,
            "comments": [{"id": cid, "databaseId": abs(hash(cid)) % 10**8, "body": body,
                          "url": "u-" + cid, "createdAt": "2026-11-01T00:00:00Z", "authorAssociation": "MEMBER", "author": user(author)}]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    d = tmp_path / "pipe"
    d.mkdir()
    (d / "diff.txt").write_text(DIFF)
    (d / "script.json").write_text("{}")
    gh = d / "gh"
    gh.write_text(GH_WRAPPER)
    cl = d / "claude"
    cl.write_text(CLAUDE_STUB)
    for p in (gh, cl):
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PIPE_DIR", str(d))
    monkeypatch.setenv("REAL_FAKE_GH", str(FAKE_GH))
    monkeypatch.setenv("PR_REVISE_FAKE_FIXTURE", str(d / "pr.json"))
    monkeypatch.setenv("PR_REVISE_WATCHER_GH", str(gh))
    monkeypatch.setenv("PR_REVISE_CLAUDE_BIN", str(cl))
    monkeypatch.setenv("PR_REVISE_WATCHER_HOME", str(tmp_path / "state"))
    # the user is a different login than the graphql viewer here so their comments survive collect
    monkeypatch.setenv("PR_REVISE_WATCHER_USER", "owner")
    monkeypatch.setenv("PR_REVISE_ACTIONABLE", "yes")
    monkeypatch.setenv("PR_REVISE_CLAUDE_TIMEOUT_S", "20")

    import config
    importlib.reload(config)
    for name in ("switch", "rules", "adversary_step", "packet_status", "decision_log", "pipeline"):
        if name in sys.modules:
            importlib.reload(sys.modules[name])
    import pipeline

    class E:
        dir = d
        mod = pipeline
        run_dir = tmp_path / "run"

        @staticmethod
        def pr(threads, reviews=None, comments=None, ticket=True):
            (d / "pr.json").write_text(json.dumps(
                {"viewer": "me", "threads": threads, "reviews": reviews or [], "comments": comments or []}))
            view = {"number": PR, "title": "Add retry", "body": "This PR adds retry to sync", "url": "http://pr",
                    "headRefName": "feat/retry", "headRefOid": "abc", "baseRefName": "main",
                    "closingIssuesReferences": [{"number": 5}] if ticket else []}
            (d / "pr_view.json").write_text(json.dumps(view))

        @staticmethod
        def script(s):
            (d / "script.json").write_text(json.dumps(s))

        @staticmethod
        def calls():
            f = d / "calls.json"
            return json.loads(f.read_text()) if f.exists() else {}

        @staticmethod
        def run(**kw):
            kw.setdefault("run_dir", str(E.run_dir))
            kw.setdefault("alerts", lambda *a: None)
            # fixes have their own tests (test_pr_revise_fixes.py); here the step is a no-op
            kw["steps"] = dict({"fixes": lambda ctx: {"status": "nothing"}}, **(kw.get("steps") or {}))
            return pipeline.run(REPO, PR, worktree=str(d), **kw)

        @staticmethod
        def rows():
            f = E.run_dir / "steps.jsonl"
            return [json.loads(x) for x in f.read_text().splitlines()]

        @staticmethod
        def packet():
            return json.loads((E.run_dir / "packet.json").read_text())

    return E


def by_id(packet):
    return {r["comment_id"]: r for r in packet["records"]}


# ---------- pure mapping ----------

def test_build_record_maps_raw_facts(env):
    bu = env.mod.build_record
    scope = {"ticket": {"found": True}}
    raw = {"is_user": True, "touches_blocked_path": False, "on_changed_line": True}
    r = bu(raw, {}, scope, None, True)
    assert r["user_instruction"] is True and r["praise_chatter_or_info_note"] is False
    assert r["security_sensitive"] is False and r["on_changed_line"] is True and r["ticket_present"] is True
    assert r["code_confirms_comment"] == "unknown"
    # user's informational note: not an instruction, an info note
    r = bu(raw, {}, scope, None, False)
    assert r["user_instruction"] is False and r["praise_chatter_or_info_note"] is True
    # non-user actionable comment is never a user instruction
    assert bu(dict(raw, is_user=False), {}, scope, None, True)["user_instruction"] is False
    # null raw facts stay unknown; failed lookup -> ticket_present false
    r = bu({"is_user": None, "touches_blocked_path": None, "on_changed_line": None}, {},
           {"ticket": {"found": False, "reason": "x"}}, None, True)
    assert r["security_sensitive"] == "unknown" and r["on_changed_line"] == "unknown"
    assert r["user_instruction"] == "unknown" and r["ticket_present"] is False
    # answers map through; unknown stays unknown; actionability failure leaves praise unknown
    ans = {"fits_scope": {"answer": True}, "code_confirms_comment": {"answer": "unknown"}}
    r = bu(raw, {}, scope, ans, None)
    assert r["fits_scope"] is True and r["code_confirms_comment"] == "unknown"
    assert r["praise_chatter_or_info_note"] == "unknown"


def test_default_claude_bin_is_absolute_and_env_overridable(monkeypatch):
    import config
    monkeypatch.delenv("PR_REVISE_CLAUDE_BIN", raising=False)
    monkeypatch.delenv("REPLY_DRAFTS_CLAUDE_BIN", raising=False)
    assert os.path.isabs(config.claude_bin()) and config.claude_bin().endswith(".local/bin/claude")
    monkeypatch.setenv("REPLY_DRAFTS_CLAUDE_BIN", "/alias")
    assert config.claude_bin() == "/alias"
    monkeypatch.setenv("PR_REVISE_CLAUDE_BIN", "/primary")
    assert config.claude_bin() == "/primary"


# ---------- end to end ----------

def test_end_to_end_fixture_pr_produces_validated_packet(env):
    env.pr([inline("c1"), inline("c2", body="please add retry in the ci file", path=".github/workflows/ci.yml", line=2)])
    res = env.run()
    assert res["status"] == "done", res
    packet = env.packet()
    assert env.mod.packet_mod.validate(packet, json.loads(json.dumps({"items": [
        {"id": r["comment_id"]} for r in packet["records"]]}))) == []
    recs = by_id(packet)
    assert recs["c1"]["pile"] == "fix" and recs["c1"]["rule_id"] == "fix-all-five"
    assert recs["c1"]["draft_reply"]
    # security block wins even though everything else is true
    assert recs["c2"]["pile"] == "ask"
    assert packet["review_state"] == "unreviewed" and packet["round"] == 1
    # ledger marked, index registered as unreviewed
    ledger = json.loads((Path(os.environ["PR_REVISE_WATCHER_HOME"]) / "ledger.json").read_text())
    assert all(ledger["comments"][c]["processed_round"] == 1 for c in ("c1", "c2"))
    import packet_status
    assert packet_status.lookup(REPO, pr=PR) == "unreviewed"
    # run.json sidecar carries durations per step
    run = json.loads((env.run_dir / "run.json").read_text())
    for step in ("collect", "scope", "facts", "actionability", "fact_check", "adversary", "drafts", "packet"):
        assert step in run["steps"] and run["steps"][step]["duration_s"] >= 0, step
    assert run["failures"] == [] and run["piles"] == {"fix": 1, "ask": 1, "ignore": 0}
    # the harvest is kept beside the packet: the live review builds reply tasks from it
    kept = json.loads((env.run_dir / "collect.json").read_text())
    assert {i["id"] for i in kept["items"]} == {"c1", "c2"}


def test_run_with_no_comments_leaves_nothing_to_review(env):
    env.pr([])
    res = env.run()
    assert res["status"] == "done", res
    assert env.packet()["records"] == []
    import packet_status
    assert packet_status.lookup(REPO, pr=PR) == "reviewed"
    assert packet_status.unreviewed() == []


def test_steps_run_in_order(env):
    env.pr([inline("c1")])
    order = []
    real = dict(env.mod.DEFAULT_STEPS)

    def wrap(name):
        def f(*a, **k):
            order.append(name)
            return real[name](*a, **k)
        return f
    steps = {n: wrap(n) for n in ("collect", "scope", "facts", "dropped_check", "answer_item",
                                  "adversary", "assign", "draft", "validate_and_mark")}
    assert env.run(steps=steps)["status"] == "done"
    assert order == ["collect", "scope", "facts", "dropped_check", "answer_item", "adversary", "draft",
                     "validate_and_mark"]


def test_user_instruction_skips_checks_but_security_still_blocks(env):
    env.pr([inline("u1", author="owner"), inline("u2", author="owner", path=".github/workflows/ci.yml", line=2)])
    res = env.run()
    assert res["status"] == "done"
    recs = by_id(env.packet())
    assert recs["u1"]["pile"] == "fix" and recs["u1"]["rule_id"] == "user-instruction-fix"
    assert recs["u2"]["pile"] == "ask" and recs["u2"]["rule_id"] == "security-user-instruction-ask"
    assert env.calls() == {k: v for k, v in env.calls().items() if k.startswith("reply-drafter")}


def test_praise_goes_to_ignore_without_fact_check(env):
    env.pr([inline("p1", body="nice work!")])
    res = env.mod.run(REPO, PR, worktree=str(env.dir), run_dir=str(env.run_dir), actionable=lambda i: False,
                      alerts=lambda *a: None)
    assert res["status"] == "done"
    assert by_id(env.packet())["p1"]["pile"] == "ignore"
    assert not [k for k in env.calls() if k.startswith(("investigator", "pr-revise"))]


# ---------- failure paths ----------

def test_step_failure_retries_once_then_routes_only_that_comment_to_ask(env):
    env.pr([inline("c1"), inline("c2")])
    env.script({"pr-revise-scope:c1": [{"exit": 1}]})
    res = env.run()
    assert res["status"] == "done"
    recs = by_id(env.packet())
    assert env.calls()["pr-revise-scope:c1"] == 2  # tried, retried once, stopped
    assert env.calls()["pr-revise-scope:c2"] == 1
    assert recs["c1"]["pile"] == "ask"
    assert any("couldn't verify" in e for e in recs["c1"]["evidence"])
    assert recs["c2"]["pile"] == "fix"
    run = json.loads((env.run_dir / "run.json").read_text())
    assert any(f["step"] == "fact_check_scope" and f["comment_id"] == "c1" for f in run["failures"])
    assert not any(f.get("comment_id") == "c2" for f in run["failures"])


def test_scope_is_answered_in_one_batched_call_for_many_comments(env):
    env.pr([inline("c1"), inline("c2")])
    ok = {"fact": "fits_scope", "answer": True, "evidence": [{"quote": TICKET_BODY, "ref": "ticket"}]}
    rest = [{"fact": "pr_did_not_drop_or_defer", "answer": True, "evidence": [{"quote": "adds retry", "ref": "pr-description"}]},
            {"fact": "small_no_design_choice", "answer": True, "evidence": [{"quote": "please add retry", "ref": "comment"}]}]
    env.script({"pr-revise-scope:None": [{"results": [{"id": c, "answers": [ok] + rest} for c in ("c1", "c2")]}]})
    assert env.run()["status"] == "done"
    calls = env.calls()
    assert calls["pr-revise-scope:None"] == 1
    assert "pr-revise-scope:c1" not in calls and "pr-revise-scope:c2" not in calls
    assert {r["pile"] for r in by_id(env.packet()).values()} == {"fix"}


def test_orchestrator_retries_a_raising_step_exactly_once(env):
    env.pr([inline("c1"), inline("c2")])
    n = {"c1": 0, "c2": 0}
    real = env.mod.DEFAULT_STEPS["answer_item"]

    def flaky(item, scope):
        n[item["id"]] += 1
        if item["id"] == "c1":
            raise RuntimeError("agent exploded")
        return real(item, scope)
    res = env.run(steps={"answer_item": flaky})
    assert res["status"] == "done"
    assert n == {"c1": 2, "c2": 1}
    recs = by_id(env.packet())
    assert recs["c1"]["pile"] == "ask" and recs["c2"]["pile"] == "fix"
    rows = [r for r in env.rows() if r["step"] == "fact_check" and r["comment_id"] == "c1"]
    assert [r["status"] for r in rows] == ["error", "error"] and "agent exploded" in rows[0]["error"]


def test_step_that_fails_once_then_succeeds_keeps_the_comment_on_its_pile(env):
    env.pr([inline("c1")])
    n = {"c1": 0}
    real = env.mod.DEFAULT_STEPS["answer_item"]

    def once(item, scope):
        n["c1"] += 1
        if n["c1"] == 1:
            raise RuntimeError("blip")
        return real(item, scope)
    env.run(steps={"answer_item": once})
    assert n["c1"] == 2 and by_id(env.packet())["c1"]["pile"] == "fix"


def test_failed_ticket_lookup_routes_comments_to_ask_with_reason(env):
    env.pr([inline("c1"), inline("u1", author="owner")])
    (env.dir / "issue_fail").write_text("1")
    res = env.run()
    assert res["status"] == "done"
    recs = by_id(env.packet())
    assert recs["c1"]["pile"] == "ask" and recs["c1"]["rule_id"] == "no-ticket-ask"
    assert recs["c1"]["facts"]["ticket_present"] is False
    assert any("ticket lookup" in e and "issue not found" in e for e in recs["c1"]["evidence"])
    # the user's own instruction is exempt from the ticket requirement
    assert recs["u1"]["pile"] == "fix"


def test_scope_step_failure_degrades_every_comment_to_ask(env):
    env.pr([inline("c1")])

    def boom(*a):
        raise RuntimeError("gh down")
    res = env.run(steps={"scope": boom})
    assert res["status"] == "done"
    rec = by_id(env.packet())["c1"]
    assert rec["pile"] == "ask" and any("scope context unavailable" in e for e in rec["evidence"])


def test_scope_failure_registers_packet_under_pr_head_branch(env, monkeypatch):
    env.pr([inline("c1")])
    monkeypatch.setattr(env.mod.run_worktree, "head_branch", lambda repo, pr: "feat/head")

    def boom(*a):
        raise RuntimeError("gh down")
    assert env.run(steps={"scope": boom})["status"] == "done"
    import packet_status
    assert packet_status.lookup(REPO, branch="feat/head") == "unreviewed"


def test_collect_failure_ends_run_and_marks_nothing(env):
    calls = []

    def boom(*a):
        calls.append(1)
        raise RuntimeError("graphql down")
    res = env.run(steps={"collect": boom})
    assert res["status"] == "failed" and len(calls) == 2
    assert not (env.run_dir / "packet.json").exists()
    assert json.loads((env.run_dir / "run.json").read_text())["failures"][0]["step"] == "collect"


def test_invalid_packet_alerts_and_marks_nothing(env):
    env.pr([inline("c1")])
    alerts, marked = [], []

    def corrupt(packet, collect, **kw):
        packet["records"][0]["evidence"] = []
        return env.mod.DEFAULT_STEPS["validate_and_mark"](packet, collect, **kw)
    res = env.run(steps={"validate_and_mark": corrupt}, alerts=lambda *a: alerts.append(a),
                  mark=lambda ids: marked.append(ids))
    assert res["status"] == "failed" and alerts and not marked
    import packet_status
    assert packet_status.lookup(REPO, pr=PR) == "none"


def test_background_never_fix_unless_rules_routed_fix(env):
    env.pr([inline("c1"), inline("c2"), inline("c3")])
    # c1: rules say ask even though facts are all true. c2: adversary upholds a refutation.
    env.script({"pr-revise-adversary:c2": [{"refutations": [
        {"fact": "fits_scope", "problem": "ticket does not mention it", "quote": TICKET_BODY, "ref": "ticket"}]}],
        "persona-judge:c2": [[{"ref_id": "c2:fits_scope", "verdict": "upheld", "reason": "r"}]]})
    real = env.mod.DEFAULT_STEPS["adversary"]

    def adv(item, scope, repo):
        out = real(item, scope, repo)
        if item["id"] == "c1":
            out["assignment"] = dict(out["assignment"], pile="ask", rule_id="forced-ask")
        return out
    res = env.run(steps={"adversary": adv})
    assert res["status"] == "done"
    recs = by_id(env.packet())
    assert recs["c1"]["pile"] == "ask" and recs["c1"]["rule_id"] == "forced-ask"
    assert recs["c2"]["pile"] == "ask" and recs["c2"]["facts"]["fits_scope"] == "unknown"
    assert recs["c3"]["pile"] == "fix"
    for r in recs.values():
        if r["pile"] == "fix":
            assert r["rule_id"] in ("fix-all-five", "user-instruction-fix")


def test_untrusted_commenter_is_forced_to_ask_not_fix(env):
    untrusted, missing = inline("c1"), inline("c2")
    untrusted["comments"][0]["authorAssociation"] = "NONE"
    del missing["comments"][0]["authorAssociation"]
    env.pr([untrusted, missing, inline("c3")])
    res = env.run()
    assert res["status"] == "done"
    recs = by_id(env.packet())
    for cid in ("c1", "c2"):
        assert recs[cid]["pile"] == "ask" and recs[cid]["rule_id"] == "untrusted-commenter-ask"
        assert any("untrusted commenter" in e for e in recs[cid]["evidence"])
    assert recs["c3"]["pile"] == "fix"


def test_paused_auto_fix_switch_keeps_background_off_fix(env):
    env.pr([inline("c1")])
    import switch
    switch.pause(REPO, "auto_fix", "test")
    res = env.run()
    assert res["status"] == "done"
    r = by_id(env.packet())["c1"]
    assert r["pile"] == "ask" and r["rule_id"] == "switch-auto-fix-paused-ask"


# ---------- logging and CLI ----------

def test_every_step_has_a_duration_row_and_failures_are_logged_by_step(env):
    env.pr([inline("c1")])
    env.script({"pr-revise-scope:c1": [{"exit": 1}]})
    env.run()
    rows = env.rows()
    assert all({"ts", "step", "attempt", "status", "duration_s", "run_id"} <= set(r) for r in rows)
    assert {r["step"] for r in rows} >= {"collect", "scope", "facts", "fact_check", "drafts", "packet"}
    run = json.loads((env.run_dir / "run.json").read_text())
    assert run["steps"]["fact_check"]["attempts"] >= 1
    assert {"step": "fact_check_scope", "comment_id": "c1"}.items() <= run["failures"][0].items()


def test_cli_run_prints_summary_and_exits_zero(env):
    env.pr([inline("c1")])
    p = subprocess.run([sys.executable, str(WATCHER / "pipeline.py"), "run", "--repo", REPO, "--pr", str(PR),
                        "--worktree", str(env.dir), "--run-dir", str(env.run_dir)],
                       capture_output=True, text=True, env=dict(os.environ, PR_REVISE_ACTIONABLE="yes"))
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["status"] == "done"


# ---------- fixes step (step 6) ----------

def _git_repo(path):
    for a in (["init", "-q", "-b", "feat"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git"] + a, cwd=path, check=True)
    (path / "a.txt").write_text("a\n")
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)


def test_fixes_step_runs_after_drafts_and_dropped_fix_keeps_packet_valid(env, tmp_path):
    env.pr([inline("c1")])
    wt = tmp_path / "wt"
    wt.mkdir()
    _git_repo(wt)
    import fixes
    order = []

    def draft(*a, **k):
        order.append("draft")
        return env.mod.DEFAULT_STEPS["draft"](*a, **k)

    def edit(task, w):
        with open(os.path.join(w, "a.txt"), "a") as fh:
            fh.write("x\n")
        return {"files": ["a.txt"]}

    def step(ctx):
        order.append("fixes")
        return fixes.run_fixes(
            ctx["records"], ctx["items"], ctx["repo"], ctx["pr"], ctx["worktree"], None, ctx["run_id"],
            apply_fix=edit, run_tests=lambda w, changed: (False, "red"), events=lambda *a: None,
            switch_get=lambda r, p: "on")
    res = env.mod.run(REPO, PR, worktree=str(wt), run_dir=str(env.run_dir), alerts=lambda *a: None,
                      steps={"fixes": step, "draft": draft})
    assert res["status"] == "done", res
    assert order == ["draft", "fixes", "draft"]  # the demoted item is redrafted as an Ask after fixes
    r = by_id(env.packet())["c1"]
    assert r["pile"] == "ask" and any("tests failed" in e for e in r["evidence"])
    assert res["piles"] == {"fix": 0, "ask": 1, "ignore": 0}
    assert res["fixes"]["asked"][0]["comment_id"] == "c1"
    assert subprocess.run(["git", "status", "--short"], cwd=wt, capture_output=True, text=True).stdout == ""


def test_demoted_fix_is_redrafted_as_ask_through_the_drafter(env, tmp_path):
    env.pr([inline("c1")])
    wt = tmp_path / "wt"
    wt.mkdir()
    _git_repo(wt)
    import fixes
    seen = []

    def draft(comments, claude_bin):
        c = comments[0]
        seen.append((c["pile"], c["reason"]))
        body = "Changing it to the new line." if c["pile"] == "fix" else "Not changed yet; want me to?"
        return [{"status": "drafted", "reply_body": body}]

    def edit(task, w):
        with open(os.path.join(w, "a.txt"), "a") as fh:
            fh.write("x\n")
        return {"files": ["a.txt"]}

    def step(ctx):
        return fixes.run_fixes(
            ctx["records"], ctx["items"], ctx["repo"], ctx["pr"], ctx["worktree"], None, ctx["run_id"],
            apply_fix=edit, run_tests=lambda w, changed: (False, "red"), events=lambda *a: None,
            switch_get=lambda r, p: "on")
    res = env.mod.run(REPO, PR, worktree=str(wt), run_dir=str(env.run_dir), alerts=lambda *a: None,
                      steps={"fixes": step, "draft": draft})
    assert res["status"] == "done", res
    assert [p for p, _ in seen] == ["fix", "ask"]
    assert "no edit was made" in seen[1][1]
    r = by_id(env.packet())["c1"]
    assert r["pile"] == "ask" and r["demoted_fix"] is True
    assert r["draft_reply"] == "Not changed yet; want me to?" and r["draft_stale"] is False


def test_demoted_fix_stays_stale_when_redraft_fails(env, tmp_path):
    env.pr([inline("c1")])
    wt = tmp_path / "wt"
    wt.mkdir()
    _git_repo(wt)
    import fixes

    def draft(comments, claude_bin):
        if comments[0]["pile"] == "fix":
            return [{"status": "drafted", "reply_body": "Changing it to the new line."}]
        return [{"status": "failed", "errors": ["boom"]}]

    def step(ctx):
        return fixes.run_fixes(
            ctx["records"], ctx["items"], ctx["repo"], ctx["pr"], ctx["worktree"], None, ctx["run_id"],
            apply_fix=lambda t, w: {"files": []}, run_tests=lambda w, changed: (True, ""), events=lambda *a: None,
            switch_get=lambda r, p: "on")
    res = env.mod.run(REPO, PR, worktree=str(wt), run_dir=str(env.run_dir), alerts=lambda *a: None,
                      steps={"fixes": step, "draft": draft})
    assert res["status"] == "done", res
    r = by_id(env.packet())["c1"]
    assert r["pile"] == "ask" and r["draft_reply"] == "" and r["draft_stale"] is True


def test_raising_fixes_step_moves_fix_items_to_ask_and_packet_stays_valid(env):
    env.pr([inline("c1")])

    def boom(ctx):
        raise RuntimeError("worktree unusable")
    res = env.run(steps={"fixes": boom})
    assert res["status"] == "done", res
    r = by_id(env.packet())["c1"]
    assert r["pile"] == "ask" and any("fixes step failed" in e for e in r["evidence"])
    assert any(f["step"] == "fixes" for f in res["failures"])


# ---------- bounded comment worker pool ----------

def test_map_ordered_runs_concurrently_bounded_and_keeps_order(env):
    import threading
    import time
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def work(i):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.05 * (6 - i))  # later items finish first: order must still follow input
        with lock:
            state["now"] -= 1
        return i * 10

    out = env.mod.map_ordered(work, range(6), workers=3)
    assert out == [0, 10, 20, 30, 40, 50]
    assert 1 < state["peak"] <= 3


def test_reply_drafts_run_concurrently_and_a_failure_only_blanks_that_draft(env, monkeypatch):
    import threading
    import time
    monkeypatch.setenv("PR_REVISE_COMMENT_WORKERS", "3")
    env.pr([inline("c1"), inline("c2"), inline("c3")])
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def draft(comments, claude_bin):
        c = comments[0]
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.2)
        with lock:
            state["now"] -= 1
        if c["id"] == "c2":
            return [{"status": "failed", "errors": ["boom"]}]
        return [{"status": "drafted", "reply_body": "reply " + c["id"]}]
    res = env.run(steps={"draft": draft})
    assert res["status"] == "done", res
    assert state["peak"] > 1
    recs = by_id(env.packet())
    assert recs["c1"]["draft_reply"] == "reply c1" and recs["c3"]["draft_reply"] == "reply c3"
    assert recs["c2"]["draft_reply"] == ""
    assert any("reply draft failed" in e for e in recs["c2"]["evidence"])


def test_comment_workers_default_and_env_override(monkeypatch):
    import pipeline
    monkeypatch.delenv("PR_REVISE_COMMENT_WORKERS", raising=False)
    assert pipeline.comment_workers() == pipeline.DEFAULT_COMMENT_WORKERS == 3
    monkeypatch.setenv("PR_REVISE_COMMENT_WORKERS", "1")
    assert pipeline.comment_workers() == 1
    monkeypatch.setenv("PR_REVISE_COMMENT_WORKERS", "junk")
    assert pipeline.comment_workers() == 3


def test_pipeline_processes_comments_concurrently_with_records_in_comment_order(env):
    import threading
    import time
    ids = ["c1", "c2", "c3", "c4", "c5"]
    env.pr([inline(i) for i in ids])
    real = env.mod.DEFAULT_STEPS["answer_item"]
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def slow(item, scope):
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.2 if item["id"] == ids[0] else 0.02)  # first comment finishes last
        try:
            return real(item, scope)
        finally:
            with lock:
                state["now"] -= 1

    result = env.run(steps={"answer_item": slow})
    assert result["status"] == "done"
    assert 1 < state["peak"] <= env.mod.comment_workers()
    assert [r["comment_id"] for r in env.packet()["records"]] == ids
    assert all(r["run_id"] for r in env.rows())
