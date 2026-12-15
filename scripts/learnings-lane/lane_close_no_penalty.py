#!/usr/bin/env python3
"""lane_close_no_penalty.py: put the learnings of a closed lane PR back to captured.

What: for a closed (unmerged) lane PR and its target: puts any of the PR's learnings that are not eligible
  (needs-human-review, rejected) back to captured. Applied learnings are left alone.
Who: the user, by hand. Not run by the lane itself.
When: after closing the PR by hand.
Errors: unknown PR, a PR that is not closed, or a target no learning row names -> message on stderr, exit 1,
  nothing written.
CLI: lane_close_no_penalty.py --pr N --target T [--learnings-dir DIR]
  DIR defaults to LOG_LEARNING_DEST, else the unified learnings dir (same as lane_writeback).
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("lane_config", HERE / "config.py")
wb = load_module("lane_writeback_cnp", HERE / "lane_writeback.py")

ELIGIBLE_AGAIN = ("needs-human-review", "rejected")

OWNER_ASSOCIATION = "OWNER"


class PrListing(list):
    """Lane PRs kept after the head-prefix filter. truncated is True when gh returned a full page
    (GH_LIST_LIMIT_ALL_PRS raw rows): gh applies --limit before the filter, so older PRs may be missing even
    when the filtered list is short."""
    truncated = False


def gh_pr_state(cwd=None):
    """All lane PRs (any state) via gh. Default for pr_state (lane_writeback no longer lists PRs; this tool is the one gh user). Returns a PrListing (a list with .truncated)."""
    out = subprocess.run(
        ["gh", "pr", "list", "--state", "all", "--label", config.LANE_LABEL, "--limit", str(config.GH_LIST_LIMIT_ALL_PRS),
         "--json", "number,state,mergeCommit,baseRefOid,comments,commits,headRefName,labels,url,isCrossRepository"],
        capture_output=True, text=True, timeout=config.GH_TIMEOUT_SECONDS, check=True, cwd=cwd).stdout
    raw = json.loads(out)
    prs = PrListing()
    prs.truncated = len(raw) >= config.GH_LIST_LIMIT_ALL_PRS
    for pr in raw:
        if not (pr.get("headRefName") or "").startswith(config.LANE_BRANCH_PREFIX):
            continue
        if pr.get("isCrossRepository"):
            continue  # fork PR: head branch name is attacker-controlled
        comments = [c for c in (pr.get("comments") or [])
                    if (c.get("authorAssociation") or "").upper() == OWNER_ASSOCIATION]
        prs.append({
            "number": pr["number"],
            "state": pr["state"],
            "head_branch": pr["headRefName"],
            "url": pr.get("url"),
            "labels": [label.get("name") for label in (pr.get("labels") or []) if label.get("name")],
            "comments": [{"url": c.get("url"), "body": c.get("body") or "", "author_association": OWNER_ASSOCIATION}
                         for c in comments],
            "merge_sha": (pr.get("mergeCommit") or {}).get("oid"),
            "base_sha": pr.get("baseRefOid") or None,
            "close_comment": (comments[-1].get("body") if comments else "") or "",
            "commits": [{"sha": c.get("oid"),
                         "message": (c.get("messageHeadline", "") + "\n\n" + c.get("messageBody", ""))}
                        for c in pr.get("commits") or []],
            "commit_messages": [(c.get("messageHeadline", "") + "\n\n" + c.get("messageBody", ""))
                                for c in pr.get("commits") or []],
        })
    return prs


def close_no_penalty(pr_number, target, learnings_dir=None, pr_state=None):
    """Returns {"pr", "target", "returned": [ids], "errors": [str]}. Writes nothing on error."""
    if learnings_dir is None:
        learnings_dir = os.environ.get("LOG_LEARNING_DEST") or str(config.UNIFIED.parent)
    res = {"pr": pr_number, "target": target, "returned": [], "errors": []}
    env = dict(os.environ, LOG_LEARNING_DEST=str(learnings_dir))
    listing = list((pr_state or gh_pr_state)())
    pr = next((cand for cand in listing if cand.get("number") == pr_number), None)
    if pr is None:
        res["errors"].append(f"PR {pr_number} not found among lane PRs")
        return res
    if (pr.get("state") or "").upper() != "CLOSED":
        res["errors"].append(f"PR {pr_number} is {pr.get('state')}, not closed without merge")
        return res
    rows = wb._rows_by_id(learnings_dir)
    if not any(r.get("improves") == target for r in rows.values()):
        res["errors"].append(f"target {target!r} not found: no learning names it")
        return res
    ids = [i for i in wb.trailer_ids(pr.get("commit_messages") or []) if i in rows]
    for lid in ids:
        if rows[lid].get("status") in ELIGIBLE_AGAIN:
            proc = wb._update(["--id", lid, "--status", "captured"], env)
            if proc.returncode != 0:
                res["errors"].append(f"{lid}: {proc.stderr.strip()}")
                return res
            res["returned"].append(lid)
    return res


def main(argv=None, pr_state=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pr", type=int, required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--learnings-dir", default=None)
    args = ap.parse_args(argv)
    res = close_no_penalty(args.pr, args.target, args.learnings_dir, pr_state)
    for e in res["errors"]:
        print(f"error: {e}", file=sys.stderr)
    if res["errors"]:
        return 1
    print(f"PR {res['pr']} closed with no penalty: {len(res['returned'])} learning(s) returned to eligible")
    return 0


if __name__ == "__main__":
    sys.exit(main())
