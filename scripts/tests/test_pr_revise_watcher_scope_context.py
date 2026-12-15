"""Tests for pr-revise-watcher/scope_context.py.

gh is a fake binary (PR_REVISE_WATCHER_GH) serving fixture files; Linear is a
local http.server (LINEAR_GRAPHQL) so the real LINEAR_API_KEY script path runs
with no network and no MCP. git runs for real against throwaway repos.
"""

import json
import os
import pathlib
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "pr-revise-watcher" / "scope_context.py"
REPO = "acme/app"

FAKE_GH = """#!/usr/bin/env bash
echo "$*" >> "$FAKE_GH_DIR/calls.log"
case "$1 $2" in
  "pr view") cat "$FAKE_GH_DIR/pr.json" ;;
  "pr diff") cat "$FAKE_GH_DIR/diff.txt" ;;
  "issue view")
    f="$FAKE_GH_DIR/issue-$3.json"
    if [ -f "$f" ]; then cat "$f"; else echo "issue $3 not found" >&2; exit 1; fi ;;
  *) echo "unexpected: $*" >&2; exit 2 ;;
esac
"""


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}).stdout


@pytest.fixture
def gh_dir(tmp_path):
    d = tmp_path / "gh"
    d.mkdir()
    gh = d / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    return d


def set_pr(gh_dir, **over):
    pr = {"number": 7, "title": "Add thing", "body": "PR body text", "url": "https://github.com/acme/app/pull/7",
          "headRefName": "feat/add-thing", "headRefOid": "abc123", "baseRefName": "main",
          "closingIssuesReferences": []}
    pr.update(over)
    (gh_dir / "pr.json").write_text(json.dumps(pr))


def set_diff(gh_dir, text=""):
    (gh_dir / "diff.txt").write_text(text)


@pytest.fixture
def linear():
    """Local stand-in for api.linear.app. Records requests; replies per `state`."""
    state = {"requests": [], "reply": {"data": {"issue": None}}}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["requests"].append({"auth": self.headers.get("Authorization"), "body": body})
            out = json.dumps(state["reply"]).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{srv.server_port}/graphql"
    yield state
    srv.shutdown()


def run(gh_dir, tmp_path, *, cwd=None, extra_env=None, args=()):
    env = {k: v for k, v in os.environ.items() if k not in ("LINEAR_API_KEY",)}
    env.update({"PR_REVISE_WATCHER_GH": str(gh_dir / "gh"), "FAKE_GH_DIR": str(gh_dir),
                "PR_REVISE_SECRETS_ENV": str(tmp_path / "no-secrets.env"),
                "LINEAR_GRAPHQL": "http://127.0.0.1:1/unreachable"})
    env.update(extra_env or {})
    return subprocess.run([sys.executable, str(SCRIPT), "--repo", REPO, "--pr", "7", *args],
                          capture_output=True, text=True, env=env, cwd=cwd or tmp_path)


def out(proc):
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


# ---------- ticket: GitHub ----------

def test_github_issue_resolved_from_closing_issues_references(gh_dir, tmp_path):
    set_pr(gh_dir, closingIssuesReferences=[
        {"number": 42, "url": "https://github.com/acme/app/issues/42",
         "repository": {"name": "app", "owner": {"login": "acme"}}}])
    set_diff(gh_dir)
    (gh_dir / "issue-42.json").write_text(json.dumps({
        "number": 42, "title": "Thing is broken", "body": "Make thing work",
        "url": "https://github.com/acme/app/issues/42"}))
    res = out(run(gh_dir, tmp_path))
    assert res["ticket"] == {
        "found": True, "source": "github", "id": "#42", "title": "Thing is broken",
        "body": "Make thing work", "url": "https://github.com/acme/app/issues/42"}
    assert "issue view 42 --repo acme/app" in (gh_dir / "calls.log").read_text()


# ---------- ticket: Linear ----------

LINEAR_ISSUE = {"identifier": "ENG-123", "title": "Linear thing", "description": "Do the linear thing",
                "url": "https://linear.app/acme/issue/ENG-123/linear-thing",
                "branchName": "eric/eng-123-linear-thing"}


def test_linear_ticket_resolved_via_api_key_script_path_no_mcp(gh_dir, tmp_path, linear):
    set_pr(gh_dir, headRefName="eric/eng-123-linear-thing")
    set_diff(gh_dir)
    linear["reply"] = {"data": {"issue": LINEAR_ISSUE}}
    res = out(run(gh_dir, tmp_path, extra_env={"LINEAR_API_KEY": "lin_api_secret",
                                               "LINEAR_GRAPHQL": linear["url"]}))
    assert res["ticket"] == {
        "found": True, "source": "linear", "id": "ENG-123", "title": "Linear thing",
        "body": "Do the linear thing", "url": LINEAR_ISSUE["url"]}
    # Direct GraphQL call carrying the raw key, to the endpoint from LINEAR_GRAPHQL.
    assert len(linear["requests"]) == 1
    assert linear["requests"][0]["auth"] == "lin_api_secret"
    assert linear["requests"][0]["body"]["variables"] == {"id": "ENG-123"}
    # No MCP: the script shells out to gh only, never to claude / an mcp tool.
    assert "mcp__" not in SCRIPT.read_text()


def test_linear_ticket_resolved_from_pr_body_when_branch_has_no_id(gh_dir, tmp_path, linear):
    set_pr(gh_dir, headRefName="feat/no-id-here",
           body="Fixes https://linear.app/acme/issue/ENG-123/linear-thing")
    set_diff(gh_dir)
    linear["reply"] = {"data": {"issue": LINEAR_ISSUE}}
    res = out(run(gh_dir, tmp_path, extra_env={"LINEAR_API_KEY": "k", "LINEAR_GRAPHQL": linear["url"]}))
    assert res["ticket"]["id"] == "ENG-123"
    assert res["ticket"]["source"] == "linear"


def test_linear_key_read_from_secrets_file(gh_dir, tmp_path, linear):
    set_pr(gh_dir, headRefName="eric/eng-123-linear-thing")
    set_diff(gh_dir)
    linear["reply"] = {"data": {"issue": LINEAR_ISSUE}}
    secrets = tmp_path / "secrets.env"
    secrets.write_text("OTHER=1\nexport LINEAR_API_KEY='from_file'\n")
    res = out(run(gh_dir, tmp_path, extra_env={"PR_REVISE_SECRETS_ENV": str(secrets),
                                               "LINEAR_GRAPHQL": linear["url"]}))
    assert res["ticket"]["found"] is True
    assert linear["requests"][0]["auth"] == "from_file"


# ---------- ticket: failed lookup yields a reason ----------

def test_failed_linear_lookup_missing_key_gives_reason_not_exception(gh_dir, tmp_path):
    set_pr(gh_dir, headRefName="eric/eng-123-linear-thing")
    set_diff(gh_dir)
    res = out(run(gh_dir, tmp_path))  # no key anywhere
    t = res["ticket"]
    assert t["found"] is False
    assert "LINEAR_API_KEY" in t["reason"]
    assert res["body"] == "PR body text"  # rest of the packet still produced


def test_failed_linear_lookup_unreachable_gives_reason(gh_dir, tmp_path):
    set_pr(gh_dir, headRefName="eric/eng-123-linear-thing")
    set_diff(gh_dir)
    res = out(run(gh_dir, tmp_path, extra_env={"LINEAR_API_KEY": "k"}))  # port 1: refused
    assert res["ticket"]["found"] is False
    assert "ENG-123" in res["ticket"]["reason"]


def test_failed_linear_lookup_issue_not_found_gives_reason(gh_dir, tmp_path, linear):
    set_pr(gh_dir, headRefName="eric/eng-123-linear-thing")
    set_diff(gh_dir)
    linear["reply"] = {"errors": [{"message": "Entity not found: Issue"}], "data": None}
    res = out(run(gh_dir, tmp_path, extra_env={"LINEAR_API_KEY": "k", "LINEAR_GRAPHQL": linear["url"]}))
    assert res["ticket"]["found"] is False
    assert "Entity not found" in res["ticket"]["reason"]


def test_failed_github_issue_lookup_gives_reason(gh_dir, tmp_path):
    set_pr(gh_dir, closingIssuesReferences=[{"number": 99}])
    set_diff(gh_dir)  # no issue-99.json: fake gh exits 1
    res = out(run(gh_dir, tmp_path))
    assert res["ticket"]["found"] is False
    assert "#99" in res["ticket"]["reason"]


def test_no_linked_ticket_gives_reason(gh_dir, tmp_path):
    set_pr(gh_dir, headRefName="feat/add-thing", body="nothing linked")
    set_diff(gh_dir)
    res = out(run(gh_dir, tmp_path))
    assert res["ticket"]["found"] is False
    assert "no linked ticket" in res["ticket"]["reason"].lower()


def test_secret_never_appears_in_output(gh_dir, tmp_path, linear):
    set_pr(gh_dir, headRefName="eric/eng-123-linear-thing")
    set_diff(gh_dir)
    linear["reply"] = {"data": {"issue": LINEAR_ISSUE}}
    proc = run(gh_dir, tmp_path, extra_env={"LINEAR_API_KEY": "lin_api_TOPSECRET",
                                            "LINEAR_GRAPHQL": linear["url"]})
    assert "TOPSECRET" not in proc.stdout + proc.stderr


# ---------- PR body ----------

def test_pr_body_and_metadata_included(gh_dir, tmp_path):
    set_pr(gh_dir, body="Line one\n\nLine two with `code`")
    set_diff(gh_dir)
    res = out(run(gh_dir, tmp_path))
    assert res["body"] == "Line one\n\nLine two with `code`"
    assert res["title"] == "Add thing"
    assert res["pr"] == 7 and res["repo"] == REPO
    assert res["head_ref"] == "feat/add-thing" and res["head_sha"] == "abc123"


def test_empty_pr_body_is_empty_string(gh_dir, tmp_path):
    set_pr(gh_dir, body=None)
    set_diff(gh_dir)
    assert out(run(gh_dir, tmp_path))["body"] == ""


# ---------- changed lines ----------

@pytest.fixture
def diff_repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "mod.txt").write_text("".join(f"line{i}\n" for i in range(1, 11)))
    (r / "old_name.txt").write_text("".join(f"keep{i}\n" for i in range(1, 9)))
    (r / "pure_old.txt").write_text("unchanged\ncontent\n")
    (r / "gone.txt").write_text("bye\n")
    git(r, "add", ".")
    git(r, "commit", "-q", "-m", "base")
    base = git(r, "rev-parse", "HEAD").strip()
    # added file
    (r / "new.txt").write_text("a\nb\nc\n")
    # modified: replace line 3, insert after line 7, append at end
    lines = [f"line{i}\n" for i in range(1, 11)]
    lines[2] = "CHANGED3\n"
    lines.insert(7, "INSERTED\n")
    lines.append("TAIL\n")
    (r / "mod.txt").write_text("".join(lines))
    # renamed with an edit on line 2
    (r / "old_name.txt").unlink()
    ren = [f"keep{i}\n" for i in range(1, 9)]
    ren[1] = "EDITED2\n"
    (r / "renamed.txt").write_text("".join(ren))
    # pure rename
    (r / "pure_old.txt").rename(r / "pure_new.txt")
    (r / "gone.txt").unlink()
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "change")
    head = git(r, "rev-parse", "HEAD").strip()
    diff = git(r, "diff", "-M", base, head)
    return r, diff, head


def by_path(res):
    return {f["path"]: f for f in res["changed_files"]}


def test_changed_lines_match_diff_for_added_modified_renamed(gh_dir, tmp_path, diff_repo):
    repo, diff, head = diff_repo
    set_pr(gh_dir, headRefOid=head)
    set_diff(gh_dir, diff)
    files = by_path(out(run(gh_dir, tmp_path, cwd=repo)))

    assert files["new.txt"]["status"] == "added"
    assert files["new.txt"]["lines"] == [1, 2, 3]

    # new-file line numbers of the added side: 3 (changed), 8 (inserted), 12 (tail)
    assert files["mod.txt"]["status"] == "modified"
    assert files["mod.txt"]["lines"] == [3, 8, 12]

    assert files["renamed.txt"]["status"] == "renamed"
    assert files["renamed.txt"]["old_path"] == "old_name.txt"
    assert files["renamed.txt"]["lines"] == [2]

    assert files["pure_new.txt"]["status"] == "renamed"
    assert files["pure_new.txt"]["old_path"] == "pure_old.txt"
    assert files["pure_new.txt"]["lines"] == []

    assert files["gone.txt"]["status"] == "deleted"
    assert files["gone.txt"]["lines"] == []
    assert set(files) == {"new.txt", "mod.txt", "renamed.txt", "pure_new.txt", "gone.txt"}


def test_changed_lines_agree_with_git_blame_of_added_lines(gh_dir, tmp_path, diff_repo):
    """Independent oracle: every listed line is one git attributes to the head commit."""
    repo, diff, head = diff_repo
    set_pr(gh_dir, headRefOid=head)
    set_diff(gh_dir, diff)
    files = by_path(out(run(gh_dir, tmp_path, cwd=repo)))
    for path in ("mod.txt", "renamed.txt"):
        blame = git(repo, "blame", "--line-porcelain", path)
        mine = []
        for ln in blame.splitlines():
            m = re.match(r"^([0-9a-f]{40}) \d+ (\d+)", ln)
            if m and m.group(1) == head:
                mine.append(int(m.group(2)))
        assert files[path]["lines"] == mine, path


def test_diff_with_multiple_hunks_and_no_newline_marker(gh_dir, tmp_path):
    set_pr(gh_dir)
    set_diff(gh_dir, "\n".join([
        "diff --git a/f.py b/f.py",
        "index 111..222 100644",
        "--- a/f.py",
        "+++ b/f.py",
        "@@ -1,3 +1,4 @@",
        " a",
        "+b",
        " c",
        " d",
        "@@ -20,2 +21,2 @@ def x():",
        "-old",
        "+new",
        " ctx",
        "\\ No newline at end of file",
        ""]))
    f = by_path(out(run(gh_dir, tmp_path)))["f.py"]
    assert f["lines"] == [2, 21]


def test_binary_file_listed_without_lines(gh_dir, tmp_path):
    set_pr(gh_dir)
    set_diff(gh_dir, "diff --git a/img.png b/img.png\nnew file mode 100644\nindex 0000000..1111111\n"
                     "Binary files /dev/null and b/img.png differ\n")
    f = by_path(out(run(gh_dir, tmp_path)))["img.png"]
    assert f["status"] == "added" and f["lines"] == []


# ---------- working copy on PR head ----------

def test_working_copy_on_pr_head(gh_dir, tmp_path, diff_repo):
    repo, diff, head = diff_repo
    set_pr(gh_dir, headRefOid=head)
    set_diff(gh_dir, diff)
    wc = out(run(gh_dir, tmp_path, cwd=repo))["working_copy"]
    assert wc["on_pr_head"] is True and wc["head"] == head


def test_working_copy_not_on_pr_head(gh_dir, tmp_path, diff_repo):
    repo, diff, head = diff_repo
    set_pr(gh_dir, headRefOid="f" * 40)
    set_diff(gh_dir, diff)
    proc = run(gh_dir, tmp_path, cwd=repo)
    wc = out(proc)["working_copy"]
    assert wc["on_pr_head"] is False and wc["head"] == head and wc["expected"] == "f" * 40
    strict = run(gh_dir, tmp_path, cwd=repo, args=["--require-head"])
    assert strict.returncode == 3


def test_working_copy_outside_git_repo_is_not_on_head(gh_dir, tmp_path):
    set_pr(gh_dir)
    set_diff(gh_dir)
    plain = tmp_path / "plain"
    plain.mkdir()
    wc = out(run(gh_dir, tmp_path, cwd=plain))["working_copy"]
    assert wc["on_pr_head"] is False and wc["head"] is None


def test_worktree_flag_selects_checkout(gh_dir, tmp_path, diff_repo):
    repo, diff, head = diff_repo
    set_pr(gh_dir, headRefOid=head)
    set_diff(gh_dir, diff)
    wc = out(run(gh_dir, tmp_path, cwd=tmp_path, args=["--worktree", str(repo)]))["working_copy"]
    assert wc["on_pr_head"] is True


# ---------- PR fetch failure is a hard error ----------

def test_pr_view_failure_exits_nonzero(gh_dir, tmp_path):
    (gh_dir / "gh").write_text("#!/usr/bin/env bash\necho boom >&2\nexit 1\n")
    proc = run(gh_dir, tmp_path)
    assert proc.returncode == 1 and "boom" in proc.stderr
