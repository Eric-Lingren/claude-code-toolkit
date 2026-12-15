"""Tests for reply_check.py and reply_drafts.py: no model, claude binary is a stub."""
import json
import os
import stat
import sys
import tempfile
import unittest

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pr-revise-watcher")
sys.path.insert(0, HERE)
import reply_check  # noqa: E402
import reply_drafts  # noqa: E402

SHARED = os.path.join(HERE, "..", "..")


def comment(id="c1", pile="ask", **kw):
    d = {"id": id, "body": "Why not use a set here?", "author": "alice", "kind": "inline",
         "pile": pile, "reason": "question about data structure"}
    d.update(kw)
    return d


def stub(tmp, body_for="Using a list keeps insertion order.", log=None):
    """A fake claude: records argv + stdin, prints a JSON reply."""
    p = os.path.join(tmp, "fakeclaude")
    with open(p, "w") as f:
        f.write("#!/usr/bin/env python3\nimport sys,json\n"
                f"open({log!r},'a').write(json.dumps({{'argv':sys.argv[1:],'stdin':sys.stdin.read()}})+'\\n')\n"
                f"print(json.dumps({{'reply_body': {body_for!r}}}))\n")
    os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
    return p


class ReplyCheck(unittest.TestCase):
    def test_clean_passes(self):
        self.assertEqual(reply_check.check("Using a list keeps order.", author="alice"), [])

    def test_handle_rejected(self):
        for b in ("@alice good catch", "alice is right", "Thanks Alice."):
            self.assertIn("reviewer-handle", [v["rule"] for v in reply_check.check(b, author="alice")])

    def test_handle_substring_ok(self):
        self.assertEqual(reply_check.check("That's a malice-free path.", author="alice"), [])

    def test_sha_rejected(self):
        self.assertIn("commit-sha", [v["rule"] for v in reply_check.check("Fixing in 3f2a9bc1.")])

    def test_meta_and_hedge_rejected(self):
        self.assertIn("meta", [v["rule"] for v in reply_check.check("As an AI, I agree.")])
        self.assertIn("hedging", [v["rule"] for v in reply_check.check("Perhaps this is wrong.")])

    def test_restates_comment(self):
        c = "This loop silently swallows every exception raised inside it."
        self.assertIn("restates-comment", [v["rule"] for v in reply_check.check(c + " Agreed.", comment_body=c)])

    def test_fix_pile_no_done_claim(self):
        self.assertIn("claims-done", [v["rule"] for v in reply_check.check("Fixed.", pile="fix")])
        self.assertEqual(reply_check.check("Fixing by guarding the nil case.", pile="fix"), [])
        self.assertEqual(reply_check.check("Fixed.", pile="ask"), [])

    def test_empty(self):
        self.assertIn("empty", [v["rule"] for v in reply_check.check("  ")])


class ReplyDrafts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.log = os.path.join(self.tmp, "calls.jsonl")

    def calls(self):
        return [json.loads(l) for l in open(self.log)]

    def test_voice_resolved_via_routing(self):
        routing = os.path.join(self.tmp, "routing.json")
        os.makedirs(os.path.join(self.tmp, "vp"))
        with open(os.path.join(self.tmp, "vp", "zz.md"), "w") as f:
            f.write("ZZ-VOICE-MARKER")
        json.dump({"profiles": {"zz": {"file": "zz.md"}}, "skills": {"pr-revise": "zz"}}, open(routing, "w"))
        r = reply_drafts.run([comment()], claude_bin=stub(self.tmp, log=self.log),
                             routing_path=routing, profiles_dir=os.path.join(self.tmp, "vp"))
        self.assertIn("ZZ-VOICE-MARKER", self.calls()[0]["stdin"])
        self.assertEqual(r[0]["status"], "drafted")

    def test_real_routing_resolves_dev_office(self):
        text = reply_drafts.resolve_voice("pr-revise")
        self.assertIn("Voice Profile", text)

    def test_voice_not_hardcoded(self):
        src = open(os.path.join(HERE, "reply_drafts.py")).read()
        self.assertNotIn("dev-office", src)

    def test_array_profiles_tolerated(self):
        routing = os.path.join(self.tmp, "r.json")
        os.makedirs(os.path.join(self.tmp, "vp"), exist_ok=True)
        for n in ("a", "b"):
            open(os.path.join(self.tmp, "vp", n + ".md"), "w").write("VOICE-" + n)
        json.dump({"profiles": {"a": {"file": "a.md"}, "b": {"file": "b.md"}}, "skills": {"s": ["a", "b"]}},
                  open(routing, "w"))
        t = reply_drafts.resolve_voice("s", routing, os.path.join(self.tmp, "vp"))
        self.assertIn("VOICE-a", t)
        self.assertIn("VOICE-b", t)

    def test_every_pile_gets_a_reply(self):
        items = [comment("a", "ask"), comment("f", "fix", fix_summary="guard nil"),
                 comment("i", "ignore"), comment("n", "ignore", kind="top")]
        r = reply_drafts.run(items, claude_bin=stub(self.tmp, log=self.log))
        self.assertEqual([x["id"] for x in r], ["a", "f", "i", "n"])
        self.assertTrue(all(x["reply_body"] and x["status"] == "drafted" for x in r))
        self.assertEqual(len(self.calls()), 4)

    def test_fix_summary_sent(self):
        reply_drafts.run([comment("f", "fix", fix_summary="guard nil case")],
                         claude_bin=stub(self.tmp, "Fixing by guarding the nil case.", self.log))
        self.assertIn("guard nil case", self.calls()[0]["stdin"])

    def test_disputed_held(self):
        r = reply_drafts.run([comment(disputed=True)], claude_bin=stub(self.tmp, log=self.log))
        self.assertTrue(r[0]["hold"])
        self.assertEqual(r[0]["intent"], "pushback")
        self.assertEqual(json.loads(self.calls()[0]["stdin"])["intent"], "pushback")

    def test_out_of_scope_followup(self):
        r = reply_drafts.run([comment(out_of_scope=True)], claude_bin=stub(self.tmp, log=self.log))
        self.assertEqual(r[0]["intent"], "followup_ticket")
        self.assertFalse(r[0]["hold"])

    def test_handle_absent_after_retry(self):
        r = reply_drafts.run([comment()], claude_bin=stub(self.tmp, "Good point alice, agreed.", self.log))
        self.assertEqual(r[0]["status"], "failed")
        self.assertIsNone(r[0]["reply_body"])
        self.assertEqual(len(self.calls()), 2)  # one retry with violations
        self.assertIn("reviewer-handle", self.calls()[1]["stdin"])

    def test_bad_json_fails(self):
        p = os.path.join(self.tmp, "bad")
        open(p, "w").write("#!/bin/sh\necho not json\n")
        os.chmod(p, 0o755)
        r = reply_drafts.run([comment()], claude_bin=p)
        self.assertEqual(r[0]["status"], "failed")

    def test_env_bin(self):
        os.environ["REPLY_DRAFTS_CLAUDE_BIN"] = stub(self.tmp, log=self.log)
        try:
            r = reply_drafts.run([comment()])
        finally:
            del os.environ["REPLY_DRAFTS_CLAUDE_BIN"]
        self.assertEqual(r[0]["status"], "drafted")

    def test_agent_registered_with_tier(self):
        tiers = json.load(open(os.path.join(SHARED, "resources", "model-tiers.json")))
        self.assertIn("reply-drafter", tiers["agents"])
        reg = json.load(open(os.path.join(SHARED, "agents", "registry.json")))
        e = [a for a in reg["agents"] if a["name"] == "reply-drafter"]
        self.assertEqual(len(e), 1)
        self.assertTrue(os.path.exists(os.path.join(SHARED, e[0]["file"])))


if __name__ == "__main__":
    unittest.main()


class StaleDraft(unittest.TestCase):
    def test_stale_draft_refused_even_when_otherwise_clean(self):
        v = reply_check.check("Using a list keeps insertion order.", author="alice", pile="ask", stale=True)
        self.assertEqual([x["rule"] for x in v], ["stale-draft"])

    def test_stale_promise_refused(self):
        v = reply_check.check('Changing it to "smoke test line".', pile="ask", stale=True)
        self.assertEqual([x["rule"] for x in v], ["stale-draft"])

    def test_not_stale_unchanged(self):
        self.assertEqual(reply_check.check("Using a list keeps insertion order.", pile="ask", stale=False), [])

    def test_cli_stale_exits_1(self):
        import subprocess
        p = subprocess.run([sys.executable, os.path.join(HERE, "reply_check.py")], capture_output=True, text=True,
                           input=json.dumps({"body": "Fine.", "pile": "ask", "stale": True}))
        self.assertEqual(p.returncode, 1)
        self.assertIn("stale-draft", p.stdout)
