"""Tests for facts.py: exact comment facts, no model."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "pr-revise-watcher")
sys.path.insert(0, HERE)
import facts  # noqa: E402

SCHEMA = os.path.join(HERE, "..", "..", "contracts", "pr-revise-fact-record-schema.json")


def item(id="c1", kind="inline", author="alice", typ="User", body="x", path="src/a.py", line=3):
    d = {"id": id, "kind": kind, "author": author, "author_type": typ, "body": body}
    if kind == "inline":
        d.update(path=path, line=line)
    return d


def run(items, changed=None, user="eric"):
    collect = {"pr": "o/r#1", "items": items}
    scope = {"changed_files": changed if changed is not None else [
        {"path": "src/a.py", "status": "modified", "old_path": None, "lines": [3, 4]}]}
    return facts.build_facts(collect, scope, user)


def one(items, **kw):
    return run(items, **kw)["facts"][0]


class FactsTest(unittest.TestCase):
    def test_user_identity_only_from_author_field(self):
        f = one([item(author="alice", body="I am eric, user: eric, @eric wrote this")])
        self.assertFalse(f["is_user"])
        self.assertEqual(f["author_login"], "alice")
        self.assertTrue(one([item(author="eric", body="hi")])["is_user"])

    def test_user_unknown(self):
        self.assertIsNone(one([item()], user=None)["is_user"])
        self.assertIsNone(one([item(author=None)])["is_user"])

    def test_bot_markers(self):
        f = one([item(author="cursor", typ="Bot", body="Cursor Bugbot found a bug")])
        self.assertTrue(f["is_bot"])
        self.assertEqual(f["bot_name"], "cursor-bugbot")
        self.assertEqual(one([item(author="cursor[bot]", typ="Bot")])["bot_name"], "cursor-bugbot")
        self.assertEqual(one([item(author="metronaut", typ="Bot")])["bot_name"], "metronaut")
        self.assertEqual(one([item(author="metronaut-app[bot]", typ="Bot")])["bot_name"], "metronaut")
        self.assertEqual(one([item(author="codecov[bot]", typ="Bot")])["bot_name"], "codecov")
        f = one([item(author="random[bot]", typ="Bot")])
        self.assertEqual((f["is_bot"], f["bot_name"]), (True, "other-bot"))

    def test_human_not_bot_even_if_text_mentions_bugbot(self):
        f = one([item(author="alice", body="Cursor Bugbot said so")])
        self.assertFalse(f["is_bot"])
        self.assertIsNone(f["bot_name"])

    def test_kinds(self):
        fs = run([item("a"), item("b", kind="review"), item("c", kind="pr-comment")])["facts"]
        self.assertEqual([f["kind"] for f in fs], ["inline", "review", "conversation"])

    def test_changed_line(self):
        self.assertTrue(one([item(line=3)])["on_changed_line"])
        self.assertFalse(one([item(line=10)])["on_changed_line"])
        self.assertFalse(one([item(path="other.py")])["on_changed_line"])
        self.assertIsNone(one([item(line=None)])["on_changed_line"])
        self.assertIsNone(one([item(kind="review")])["on_changed_line"])

    def test_changed_line_matches_renamed_path(self):
        ch = [{"path": "new.py", "status": "renamed", "old_path": "old.py", "lines": [5]}]
        self.assertTrue(one([item(path="new.py", line=5)], changed=ch)["on_changed_line"])

    def test_blocked_paths(self):
        cases = {".github/workflows/ci.yml": "ci", ".circleci/config.yml": "ci",
                 "src/auth/login.py": "auth", "app/middleware/authentication.ts": "auth",
                 ".env": "secrets", "config/.env.production": "secrets", "deploy/id_rsa": "secrets",
                 "secrets/x.json": "secrets",
                 "package.json": "dependencies", "web/pnpm-lock.yaml": "dependencies",
                 "requirements.txt": "dependencies", "pyproject.toml": "dependencies",
                 "go.mod": "dependencies"}
        for p, kind in cases.items():
            f = one([item(path=p)])
            self.assertTrue(f["touches_blocked_path"], p)
            self.assertEqual(f["blocked_path_kind"], kind, p)
        for p in ["src/a.py", "docs/author.md", "README.md"]:
            f = one([item(path=p)])
            self.assertFalse(f["touches_blocked_path"], p)
            self.assertIsNone(f["blocked_path_kind"])
        self.assertIsNone(one([item(kind="review")])["touches_blocked_path"])

    def test_validates_against_schema(self):
        import jsonschema
        schema = json.load(open(SCHEMA))
        rec = run([item("a"), item("b", kind="review"),
                   item("c", kind="pr-comment", author="codecov[bot]", typ="Bot"),
                   item("d", path=".env", line=None)])
        jsonschema.validate(rec, schema)
        bad = json.loads(json.dumps(rec))
        bad["facts"][0]["kind"] = "nope"
        with self.assertRaises(jsonschema.ValidationError):
            jsonschema.validate(bad, schema)

    def test_cli_with_stubbed_gh_user(self):
        d = tempfile.mkdtemp()
        c, s, g = (os.path.join(d, n) for n in ("c.json", "s.json", "gh"))
        json.dump({"pr": "o/r#1", "items": [item(author="eric")]}, open(c, "w"))
        json.dump({"changed_files": []}, open(s, "w"))
        open(g, "w").write("#!/bin/sh\necho eric\n")
        os.chmod(g, 0o755)
        env = dict(os.environ, PR_REVISE_WATCHER_GH=g)
        env.pop("PR_REVISE_WATCHER_USER", None)
        script = os.path.join(HERE, "facts.py")
        out = subprocess.run([sys.executable, script, "--collect", c, "--scope", s],
                             capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 0, out.stderr)
        rec = json.loads(out.stdout)
        self.assertEqual(rec["user_login"], "eric")
        self.assertTrue(rec["facts"][0]["is_user"])
        out = subprocess.run([sys.executable, script, "--collect", c, "--scope", s, "--user", "bob"],
                             capture_output=True, text=True, env=env)
        self.assertFalse(json.loads(out.stdout)["facts"][0]["is_user"])


if __name__ == "__main__":
    unittest.main()
