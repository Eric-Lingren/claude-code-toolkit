"""ledger_checks: positive and negative cases for the four checks it keeps, plus CLI exit codes."""
import importlib.util
import subprocess
import sys
from pathlib import Path

LANE = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("ledger_checks_under_test", LANE / "ledger_checks.py")
lc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lc)
CLI = LANE / "ledger_checks.py"


def test_quote_in_text_pass_and_fail():
    assert lc.quote_in_text("hello world", "say hello world now")["ok"]
    result = lc.quote_in_text("goodbye", "say hello world now")
    assert not result["ok"] and "not found" in result["reason"]


def test_quote_in_text_empty_quote():
    result = lc.quote_in_text("", "abc")
    assert not result["ok"] and "empty" in result["reason"]
    assert not lc.quote_in_text("   ", "abc")["ok"]


def test_quote_in_text_whitespace_is_verbatim():
    assert not lc.quote_in_text("hello  world", "hello world")["ok"]


def test_quote_in_text_crlf_normalized():
    assert lc.quote_in_text("a\nb", "x a\r\nb y")["ok"]
    assert lc.quote_in_text("a\r\nb", "x a\nb y")["ok"]


def test_quote_in_text_repeated_still_passes():
    result = lc.quote_in_text("ab", "ab ab")
    assert result["ok"] and result["count"] == 2


def test_quotes_cover_source_with_connectors():
    result = lc.quotes_cover_source(["add tests", "fix lint"], "add tests and fix lint")
    assert result["ok"], result
    assert lc.quotes_cover_source(["add tests", "fix lint"], "add tests, then also fix lint.")["ok"]


def test_quotes_cover_source_rejects_uncovered_ask():
    result = lc.quotes_cover_source(["add tests"], "add tests and rewrite the parser")
    assert not result["ok"] and "rewrite" in result["reason"]


def test_quotes_cover_source_missing_quote_and_empty():
    result = lc.quotes_cover_source(["nope"], "add tests")
    assert not result["ok"] and "not found" in result["reason"]
    assert not lc.quotes_cover_source([], "add tests")["ok"]
    assert not lc.quotes_cover_source([""], "add tests")["ok"]


def test_quotes_cover_source_repeated_quote_covers_all_occurrences():
    assert lc.quotes_cover_source(["go"], "go and go")["ok"]


def test_quotes_cover_source_crlf():
    assert not lc.quotes_cover_source(["a b"], "a\r\nb")["ok"]
    assert lc.quotes_cover_source(["a\nb"], "a\r\nb")["ok"]


def _repo(tmp_path):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)
    git("init", "-q")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (tmp_path / "f.txt").write_text("one\ntwo\nthree\n")
    git("add", ".")
    git("commit", "-qm", "c1")
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True).stdout.strip()
    (tmp_path / "f.txt").write_text("changed\n")
    git("commit", "-qam", "c2")
    return sha


def test_quote_at_sha(tmp_path):
    sha = _repo(tmp_path)
    assert lc.quote_at_sha("two", "f.txt", sha, repo=tmp_path)["ok"]
    result = lc.quote_at_sha("two", "f.txt", "HEAD", repo=tmp_path)
    assert not result["ok"] and "not found" in result["reason"]
    result = lc.quote_at_sha("two", "missing.txt", sha, repo=tmp_path)
    assert not result["ok"] and "cannot read" in result["reason"]
    result = lc.quote_at_sha("two", "f.txt", "deadbeef", repo=tmp_path)
    assert not result["ok"] and "cannot read" in result["reason"]


def test_old_text_matches_once():
    assert lc.old_text_matches_once("foo", "a foo b")["ok"]
    result = lc.old_text_matches_once("foo", "a bar")
    assert not result["ok"] and "0 matches" in result["reason"]
    result = lc.old_text_matches_once("foo", "foo foo")
    assert not result["ok"] and "2 matches" in result["reason"]
    assert not lc.old_text_matches_once("", "abc")["ok"]


def test_old_text_matches_once_overlapping_counts():
    assert not lc.old_text_matches_once("aa", "aaa")["ok"]


def run(*args):
    return subprocess.run([sys.executable, str(CLI), *args], capture_output=True, text=True)


def test_cli_pass_and_fail(tmp_path):
    text_path = tmp_path / "t.txt"
    text_path.write_text("hello world\n")
    completed = run("quote-in-text", "--quote", "hello", "--file", str(text_path))
    assert completed.returncode == 0 and '"ok": true' in completed.stdout
    completed = run("quote-in-text", "--quote", "nope", "--file", str(text_path))
    assert completed.returncode == 1 and "not found" in completed.stderr


def test_cli_old_text(tmp_path):
    text_path = tmp_path / "t.txt"
    text_path.write_text("a\nb\n")
    completed = run("old-text-matches-once", "--old", "zz", "--file", str(text_path))
    assert completed.returncode == 1 and "0 matches" in completed.stderr


def test_cli_covers(tmp_path):
    completed = run("quotes-cover-source", "--quote", "a b", "--quote", "c", "--source", "a b and c")
    assert completed.returncode == 0
    completed = run("quotes-cover-source", "--quote", "a b", "--source", "a b and zebra")
    assert completed.returncode == 1 and "zebra" in completed.stderr


def test_cli_quote_at_sha(tmp_path):
    sha = _repo(tmp_path)
    assert run("quote-at-sha", "--quote", "two", "--path", "f.txt", "--sha", sha, "--repo", str(tmp_path)).returncode == 0
    completed = run("quote-at-sha", "--quote", "two", "--path", "f.txt", "--sha", "HEAD", "--repo", str(tmp_path))
    assert completed.returncode == 1 and "not found" in completed.stderr


def test_cli_dropped_subcommands_are_gone():
    for cmd in ("quote-in-new-text", "line-of-quote", "quote-in-changed-lines"):
        assert run(cmd, "--quote", "a", "--text", "a").returncode == 2


def test_module_exports_only_the_four_checks():
    public = {name for name, member in vars(lc).items() if callable(member) and not name.startswith("_") and member.__module__ == lc.__name__}
    assert {"quote_in_text", "quote_at_sha", "quotes_cover_source", "old_text_matches_once"} <= public
    assert not {"quote_in_new_text", "quote_in_changed_lines", "line_of_quote"} & public


def test_cli_bad_usage_and_unreadable_file(tmp_path):
    assert run().returncode == 2
    completed = run("quote-in-text", "--quote", "a", "--file", str(tmp_path / "missing"))
    assert completed.returncode == 1 and "cannot read" in completed.stderr


def _hang(*args, **kwargs):
    raise subprocess.TimeoutExpired(args[0], kwargs.get("timeout"))


def test_quote_at_sha_git_timeout_is_failed_check(monkeypatch):
    monkeypatch.setattr(lc.subprocess, "run", _hang)
    result = lc.quote_at_sha("x", "a.md", "abc")
    assert not result["ok"] and "timed out" in result["reason"]
