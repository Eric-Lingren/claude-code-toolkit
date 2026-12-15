#!/usr/bin/env python3
"""scope_context.py - gather the scope context for one PR before the worker starts.

Usage: scope_context.py --repo Org/Repo --pr N [--worktree PATH] [--require-head]

Prints one JSON object on stdout:
  repo, pr, url, title, body            the PR description is always included
  head_ref, head_sha, base_ref
  ticket        {found: true, source: "github"|"linear", id, title, body, url}
                {found: false, reason: "<why>"}   (a failed lookup never raises)
  changed_files [{path, status: added|modified|renamed|deleted, old_path, lines}]
                `lines` are the new-side line numbers this PR added or changed
  working_copy  {path, head, expected, on_pr_head}

Ticket resolution:
  GitHub  closingIssuesReferences on the PR, then `gh issue view`.
  Linear  identifier from the branch name (gitBranchName is "user/eng-123-title"),
          else from the PR body; looked up with a direct GraphQL call using
          LINEAR_API_KEY (env, else ~/.dotfiles/local/secrets.env). This is the
          same script path as pick-fetch-linear.sh, never the Linear MCP.
This runs before Claude starts, so the secret never reaches the worker and is
never printed. A missing key, network error or unknown issue becomes the
ticket's `reason` so the affected comments can route to Ask.

Exit: 0 ok; 1 PR or diff could not be fetched; 3 --require-head and the working
copy is not on the PR head.

Test hooks: PR_REVISE_WATCHER_GH (gh binary), LINEAR_GRAPHQL (endpoint),
PR_REVISE_SECRETS_ENV (secrets file path).
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

import config

GIT_TIMEOUT_SECONDS = 30
HTTP_TIMEOUT_SECONDS = 30

LINEAR_Q = "query Issue($id: String!) { issue(id: $id) { identifier title description url branchName } }"
# Linear identifier: team key + number. Branch names are lowercase ("eng-123-title").
BRANCH_ID_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9]{0,9}-\d+)(?![A-Za-z0-9])")
BODY_URL_RE = re.compile(r"linear\.app/[^/\s]+/issue/([A-Za-z][A-Za-z0-9]*-\d+)")
BODY_MAGIC_RE = re.compile(r"(?i)\b(?:closes|fixes|resolves|part of|ref|refs)\s+([A-Z][A-Z0-9]{0,9}-\d+)\b")


class FetchError(Exception):
    pass


def run_gh(args):
    try:
        r = subprocess.run([config.gh_bin(), *args], capture_output=True, text=True, timeout=config.GH_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as e:
        raise FetchError(f"gh failed to run: {e}")
    if r.returncode != 0:
        raise FetchError(r.stderr.strip() or f"gh exited {r.returncode}")
    return r.stdout


# ---------- diff -> changed lines ----------

def _unquote(path):
    if len(path) >= 2 and path[0] == path[-1] == '"':
        return path[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return path


def _strip_side(p):
    p = _unquote(p.split("\t")[0])
    return p[2:] if p[:2] in ("a/", "b/") else p


def parse_diff(text):
    files, cur, new_ln = [], None, 0
    for line in text.splitlines():
        if line.startswith("diff --git "):
            m = re.match(r'^diff --git "?a/(.*?)"? "?b/(.*?)"?$', line)
            path = m.group(2) if m else ""
            cur = {"path": path, "status": "modified", "old_path": None, "lines": []}
            files.append(cur)
            new_ln = 0
            continue
        if cur is None:
            continue
        if line.startswith("@@"):
            m = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)", line)
            new_ln = int(m.group(1)) if m else 0
            cur["_in_hunk"] = True
        elif cur.get("_in_hunk"):
            if line.startswith("+"):
                cur["lines"].append(new_ln)
                new_ln += 1
            elif line.startswith(" "):
                new_ln += 1
            # '-' lines and '\ No newline' markers do not advance the new side
        elif line.startswith("new file mode"):
            cur["status"] = "added"
        elif line.startswith("deleted file mode"):
            cur["status"] = "deleted"
        elif line.startswith("rename from "):
            cur["status"], cur["old_path"] = "renamed", _unquote(line[len("rename from "):])
        elif line.startswith("rename to "):
            cur["path"] = _unquote(line[len("rename to "):])
        elif line.startswith("+++ ") and not line.startswith("+++ /dev/null"):
            cur["path"] = _strip_side(line[4:])
        elif line.startswith("--- ") and not line.startswith("--- /dev/null") and cur["status"] == "deleted":
            cur["path"] = _strip_side(line[4:])
    for f in files:
        f.pop("_in_hunk", None)
    return files


# ---------- working copy ----------

def working_copy(path, expected):
    head = None
    try:
        r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
        if r.returncode == 0:
            head = r.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        pass
    return {"path": os.path.abspath(path), "head": head, "expected": expected,
            "on_pr_head": bool(head) and head == expected}


# ---------- ticket ----------

def github_ticket(ref, repo):
    num = ref.get("number")
    r = ref.get("repository") or {}
    owner, name = (r.get("owner") or {}).get("login"), r.get("name")
    target = f"{owner}/{name}" if owner and name else repo
    try:
        d = json.loads(run_gh(["issue", "view", str(num), "--repo", target,
                               "--json", "number,title,body,url"]))
    except (FetchError, ValueError) as e:
        return {"found": False, "reason": f"GitHub issue #{num} lookup failed: {e}"}
    return {"found": True, "source": "github", "id": f"#{d.get('number', num)}",
            "title": d.get("title") or "", "body": d.get("body") or "", "url": d.get("url") or ref.get("url") or ""}


def linear_key():
    key = os.environ.get("LINEAR_API_KEY")
    if key:
        return key
    path = os.environ.get("PR_REVISE_SECRETS_ENV") or os.path.expanduser("~/.dotfiles/local/secrets.env")
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                m = re.match(r"^\s*(?:export\s+)?LINEAR_API_KEY\s*=\s*(.*?)\s*$", line)
                if m:
                    return m.group(1).strip("'\"") or None
    except OSError:
        pass
    return None


def linear_candidates(branch, body):
    seen, out = set(), []
    found = [m.upper() for m in BRANCH_ID_RE.findall(branch or "")]
    found += [m.upper() for m in BODY_URL_RE.findall(body or "")]
    found += [m.upper() for m in BODY_MAGIC_RE.findall(body or "")]
    for i in found:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def linear_lookup(ident, key):
    req = urllib.request.Request(
        os.environ.get("LINEAR_GRAPHQL", "https://api.linear.app/graphql"),
        data=json.dumps({"query": LINEAR_Q, "variables": {"id": ident}}).encode(),
        headers={"Content-Type": "application/json", "Authorization": key})
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            d = json.load(e)
        except ValueError:
            raise FetchError(f"HTTP {e.code}")
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise FetchError(f"request failed: {getattr(e, 'reason', e)}")
    if d.get("errors"):
        raise FetchError("; ".join(x.get("message", "error") for x in d["errors"]))
    issue = (d.get("data") or {}).get("issue")
    if not issue:
        raise FetchError("issue not found")
    return issue


def linear_ticket(branch, body):
    cands = linear_candidates(branch, body)
    if not cands:
        return None
    key = linear_key()
    if not key:
        return {"found": False,
                "reason": f"Linear ticket {cands[0]} not fetched: LINEAR_API_KEY not set "
                          "(add it to ~/.dotfiles/local/secrets.env)"}
    reasons = []
    for ident in cands:
        try:
            i = linear_lookup(ident, key)
        except FetchError as e:
            reasons.append(f"{ident}: {str(e).replace(key, '***')}")
            continue
        return {"found": True, "source": "linear", "id": i.get("identifier") or ident,
                "title": i.get("title") or "", "body": i.get("description") or "", "url": i.get("url") or ""}
    return {"found": False, "reason": "Linear lookup failed for " + "; ".join(reasons)}


def resolve_ticket(pr, repo):
    refs = pr.get("closingIssuesReferences") or []
    if refs:
        return github_ticket(refs[0], repo)
    t = linear_ticket(pr.get("headRefName"), pr.get("body"))
    return t or {"found": False, "reason": "no linked ticket found (no closing issue, no Linear id in branch or PR body)"}


# ---------- main ----------

def build(repo, pr_num, worktree):
    try:
        pr = json.loads(run_gh(["pr", "view", str(pr_num), "--repo", repo, "--json",
                                "number,title,body,url,headRefName,headRefOid,baseRefName,closingIssuesReferences"]))
        diff = run_gh(["pr", "diff", str(pr_num), "--repo", repo])
    except (FetchError, ValueError) as e:
        raise FetchError(f"cannot fetch PR {repo}#{pr_num}: {e}")
    return {
        "repo": repo, "pr": pr_num, "url": pr.get("url") or "", "title": pr.get("title") or "",
        "body": pr.get("body") or "",
        "head_ref": pr.get("headRefName"), "head_sha": pr.get("headRefOid"), "base_ref": pr.get("baseRefName"),
        "ticket": resolve_ticket(pr, repo),
        "changed_files": parse_diff(diff),
        "working_copy": working_copy(worktree, pr.get("headRefOid")),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--worktree", default=os.getcwd())
    ap.add_argument("--require-head", action="store_true")
    a = ap.parse_args(argv)
    try:
        res = build(a.repo, a.pr, a.worktree)
    except FetchError as e:
        print(f"scope_context: {e}", file=sys.stderr)
        return 1
    print(json.dumps(res, indent=2))
    if a.require_head and not res["working_copy"]["on_pr_head"]:
        print("scope_context: working copy is not on the PR head", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
