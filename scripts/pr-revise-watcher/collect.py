#!/usr/bin/env python3
"""Collect: harvest every comment on a PR (fully paginated) and report only what is new.

What: pulls reviewThreads (and each thread's comments), reviews and PR-level comments with
cursor pagination (nothing is capped or silently truncated), applies the pr-revise harvest
filter, then asks the ledger which comments still need work. Prints one JSON document:
  {"pr", "round", "stacks_on_round", "prior_round_ids", "counts": {"new", "edited"},
   "fetched": {"threads", "thread_comments", "reviews", "pr_comments"}, "items": [...]}
Each item is one comment to work on: id, database_id, kind (inline | review | pr-comment),
status (new | edited), author, author_type, body, url, plus thread_id, path, line and
thread_history (the FULL thread, oldest first, including the user's own comments) for inline
comments, and state for reviews. Round 2+ stacks on round 1: prior_round_ids lists what the
earlier rounds already processed.
When: the pr-revise watcher runs this per PR. It never marks anything processed: the packet
slice calls ledger.mark_processed(ids) once a packet validates.

Filter (mirrors skills/pr-revise harvest, except replies in the user's own threads count):
resolved threads are skipped; the user's own comments are history, never items; bot-authored
PR-level comments and review summaries are dropped; bot inline-thread comments are kept (marked untrusted unless allowlisted); every item carries
trusted (author_association in config.TRUSTED_AUTHOR_ASSOCIATIONS, the viewer, or an allowlisted
bot; missing = untrusted) and the pipeline forces untrusted items to Ask;
reviews with an empty body are dropped.

Usage: collect.py <owner/repo> <pr-number> [--hostname HOST]
Test hooks: PR_REVISE_WATCHER_GH replaces `gh`; PR_REVISE_WATCHER_HOME relocates the ledger.
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402
import ledger  # noqa: E402

PAGE = 100

AUTHOR = "authorAssociation author { login __typename }"
COMMENT_FIELDS = "id databaseId body url createdAt " + AUTHOR
PAGE_INFO = "pageInfo { hasNextPage endCursor }"

Q_THREADS = """
query PrReviseThreads($owner: String!, $repo: String!, $number: Int!, $cursor: String) {
  viewer { login }
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      reviewThreads(first: 100, after: $cursor) {
        %(page_info)s
        nodes {
          id isResolved path line
          comments(first: 100) {
            %(page_info)s
            nodes { %(comment)s }
          }
        }
      }
    }
  }
}
""" % {"page_info": PAGE_INFO, "comment": COMMENT_FIELDS}

Q_THREAD_COMMENTS = """
query PrReviseThreadComments($threadId: ID!, $cursor: String) {
  node(id: $threadId) {
    ... on PullRequestReviewThread {
      comments(first: 100, after: $cursor) {
        %(page_info)s
        nodes { %(comment)s }
      }
    }
  }
}
""" % {"page_info": PAGE_INFO, "comment": COMMENT_FIELDS}

Q_REVIEWS = """
query PrReviseReviews($owner: String!, $repo: String!, $number: Int!, $cursor: String) {
  viewer { login }
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      reviews(first: 100, after: $cursor) {
        %(page_info)s
        nodes { id databaseId state body url submittedAt %(author)s }
      }
    }
  }
}
""" % {"page_info": PAGE_INFO, "author": AUTHOR}

Q_COMMENTS = """
query PrReviseComments($owner: String!, $repo: String!, $number: Int!, $cursor: String) {
  viewer { login }
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      comments(first: 100, after: $cursor) {
        %(page_info)s
        nodes { %(comment)s }
      }
    }
  }
}
""" % {"page_info": PAGE_INFO, "comment": COMMENT_FIELDS}


def gh_graphql(query, variables, hostname=None):
    gh = os.environ.get("PR_REVISE_WATCHER_GH", "gh")
    cmd = [gh, "api", "graphql"]
    if hostname:
        cmd += ["--hostname", hostname]
    cmd += ["-f", "query=" + query]
    for key, value in variables.items():
        if value is None:
            continue
        cmd += ["-F" if isinstance(value, int) else "-f", "%s=%s" % (key, value)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=config.GH_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise RuntimeError("gh timed out after %ss" % config.GH_TIMEOUT_SECONDS)
    if proc.returncode != 0:
        raise RuntimeError("gh failed: " + proc.stderr.strip())
    try:
        body = json.loads(proc.stdout)
    except ValueError as exc:
        raise RuntimeError("gh returned non-JSON output: %s" % exc)
    if body.get("errors"):
        msgs = "; ".join(e.get("message", "") for e in body["errors"])
        if "Resource not accessible by integration" in msgs:
            msgs += " (SSO authorization required: run `gh auth refresh -h <hostname>`)"
        raise RuntimeError("graphql errors: " + msgs)
    return body["data"]


def _pages(query, variables, pick, hostname):
    """Yield (data, connection) for every page of the connection pick(data) points at."""
    cursor = None
    while True:
        data = gh_graphql(query, dict(variables, cursor=cursor), hostname)
        conn = pick(data)
        yield data, conn
        info = conn["pageInfo"]
        if not info["hasNextPage"]:
            return
        cursor = info["endCursor"]


def fetch_pr(repo, number, hostname=None):
    """Return {"viewer", "threads", "reviews", "comments"} with every page followed."""
    owner, name = repo.split("/", 1)
    v = {"owner": owner, "repo": name, "number": int(number)}
    viewer = None
    threads = []
    for data, conn in _pages(Q_THREADS, v, lambda d: d["repository"]["pullRequest"]["reviewThreads"], hostname):
        viewer = data["viewer"]["login"]
        for node in conn["nodes"]:
            comments = list(node["comments"]["nodes"])
            info = node["comments"]["pageInfo"]
            if info["hasNextPage"]:
                # The first inner page is already in hand; resume after its cursor.
                comments += _resume({"threadId": node["id"]}, info["endCursor"], hostname)
            threads.append(dict(node, comments=comments))
    reviews = []
    for data, conn in _pages(Q_REVIEWS, v, lambda d: d["repository"]["pullRequest"]["reviews"], hostname):
        viewer = viewer or data["viewer"]["login"]
        reviews += conn["nodes"]
    pr_comments = []
    for data, conn in _pages(Q_COMMENTS, v, lambda d: d["repository"]["pullRequest"]["comments"], hostname):
        viewer = viewer or data["viewer"]["login"]
        pr_comments += conn["nodes"]
    return {"viewer": viewer, "threads": threads, "reviews": reviews, "comments": pr_comments}


def _resume(variables, cursor, hostname):
    out = []
    while True:
        data = gh_graphql(Q_THREAD_COMMENTS, dict(variables, cursor=cursor), hostname)
        conn = data["node"]["comments"]
        out += conn["nodes"]
        if not conn["pageInfo"]["hasNextPage"]:
            return out
        cursor = conn["pageInfo"]["endCursor"]


def _author(node):
    author = node.get("author") or {}
    return author.get("login"), author.get("__typename")


def trust(node, login, typ, me):
    """Return (trusted, reason). Fail closed: a missing association is untrusted."""
    if login is not None and login == me:
        return True, None
    if typ == "Bot":
        if login in config.TRUSTED_BOT_LOGINS:
            return True, None
        return False, "untrusted commenter: bot %s is not in the allowlist" % login
    assoc = node.get("authorAssociation")
    if assoc in config.TRUSTED_AUTHOR_ASSOCIATIONS:
        return True, None
    return False, "untrusted commenter: author_association is %s" % (assoc or "missing")


def _history_entry(c):
    login, typ = _author(c)
    return {"id": c["id"], "author": login, "author_type": typ, "body": c.get("body") or "",
            "url": c.get("url"), "created_at": c.get("createdAt")}


def _stamp(item, node, login, typ, me):
    """Record the trust verdict on the item. Untrusted items stay visible but never reach Fix."""
    ok, reason = trust(node, login, typ, me)
    item["author_association"] = node.get("authorAssociation")
    item["trusted"] = ok
    if not ok:
        item["untrusted_reason"] = reason


def candidates(pr):
    """Apply the harvest filter. Returns ordered candidate items (before the ledger)."""
    me = pr["viewer"]
    items = []
    for t in pr["threads"]:
        if t.get("isResolved"):
            continue
        history = [_history_entry(c) for c in t["comments"]]
        for idx, c in enumerate(t["comments"]):
            login, typ = _author(c)
            # The viewer's own thread starter is an instruction to harvest (poll.signals treats it
            # as a trigger); the viewer's replies, in any thread, are context only.
            if login == me and idx != 0:
                continue
            items.append({"id": c["id"], "database_id": c.get("databaseId"), "kind": "inline",
                          "author": login, "author_type": typ, "body": c.get("body") or "",
                          "url": c.get("url"), "thread_id": t["id"], "path": t.get("path"),
                          "line": t.get("line"), "thread_history": history})
            _stamp(items[-1], c, login, typ, me)
    for r in pr["reviews"]:
        login, typ = _author(r)
        if not (r.get("body") or "").strip() or login == me or typ == "Bot":
            continue
        items.append({"id": r["id"], "database_id": r.get("databaseId"), "kind": "review",
                      "author": login, "author_type": typ, "body": r["body"],
                      "url": r.get("url"), "state": r.get("state")})
        _stamp(items[-1], r, login, typ, me)
    for c in pr["comments"]:
        login, typ = _author(c)
        if login == me or typ == "Bot":
            continue
        items.append({"id": c["id"], "database_id": c.get("databaseId"), "kind": "pr-comment",
                      "author": login, "author_type": typ, "body": c.get("body") or "",
                      "url": c.get("url")})
        _stamp(items[-1], c, login, typ, me)
    return items


def collect(repo, number, hostname=None):
    pr = fetch_pr(repo, number, hostname)
    pr_key = "%s#%s" % (repo, number)
    cands = candidates(pr)
    seen = ledger.observe(pr_key, cands)
    items = []
    for item in cands:
        status = seen["statuses"][item["id"]]
        if status == "known":
            continue
        item["status"] = status
        item["fingerprint"] = ledger.fingerprint(item["body"])
        items.append(item)
    # Mark which history entries are the ones to act on (the rest are context).
    new_ids = {i["id"] for i in items}
    for item in items:
        for h in item.get("thread_history", []):
            h["is_new"] = h["id"] in new_ids
    return {
        "pr": pr_key,
        "round": seen["round"],
        "stacks_on_round": seen["stacks_on_round"],
        "prior_round_ids": seen["prior_round_ids"],
        "counts": {"new": sum(1 for i in items if i["status"] == "new"),
                   "edited": sum(1 for i in items if i["status"] == "edited")},
        "fetched": {"threads": len(pr["threads"]),
                    "thread_comments": sum(len(t["comments"]) for t in pr["threads"]),
                    "reviews": len(pr["reviews"]), "pr_comments": len(pr["comments"])},
        "items": items,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Harvest new PR comments through the ledger.")
    ap.add_argument("repo", help="owner/repo")
    ap.add_argument("number", type=int)
    ap.add_argument("--hostname")
    args = ap.parse_args(argv)
    try:
        result = collect(args.repo, args.number, args.hostname)
    except RuntimeError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
