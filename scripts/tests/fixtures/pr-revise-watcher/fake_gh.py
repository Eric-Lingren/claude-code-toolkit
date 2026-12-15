#!/usr/bin/env python3
"""Fake `gh` for pr-revise-watcher tests: serves a paginated PR from a JSON fixture.

Env: PR_REVISE_FAKE_FIXTURE (path to fixture json), PR_REVISE_FAKE_LOG (optional, appends
one line per call: the operation name). Honors `first: N` and `after: $cursor` in the query,
so a client that does not follow pageInfo only ever sees the first page.

Fixture: {"viewer": "me", "threads": [{id, isResolved, path, line, comments: [...]}],
          "reviews": [...], "comments": [...]}
"""
import json
import os
import re
import sys


def parse_args(argv):
    out = {}
    i = 0
    while i < len(argv):
        if argv[i] in ("-f", "-F") and i + 1 < len(argv):
            k, _, v = argv[i + 1].partition("=")
            out[k] = v
            i += 2
        else:
            i += 1
    return out


def page(items, first, cursor):
    start = int(cursor) if cursor else 0
    chunk = items[start:start + first]
    end = start + len(chunk)
    return {"pageInfo": {"hasNextPage": end < len(items),
                         "endCursor": str(end) if end < len(items) else None},
            "nodes": chunk}


def firsts(query, name):
    m = re.search(name + r"\(first:\s*(\d+)", query)
    return int(m.group(1)) if m else 100


def emit(obj):
    print(json.dumps(obj))
    return 0


def main():
    if sys.argv[1:3] != ["api", "graphql"]:
        sys.stderr.write("fake gh: unsupported args\n")
        return 2
    a = parse_args(sys.argv[3:])
    q = a["query"]
    fx = json.load(open(os.environ["PR_REVISE_FAKE_FIXTURE"]))
    op = re.search(r"query\s+(\w+)", q).group(1)
    log = os.environ.get("PR_REVISE_FAKE_LOG")
    if log:
        with open(log, "a") as fh:
            fh.write(op + "\n")
    cursor = a.get("cursor")
    if op == "PrRevisePrs":
        return emit({"data": {"viewer": {"login": fx["viewer"]},
                              "search": page(fx["prs"], firsts(q, "search"), cursor)}})
    if "by_pr" in fx:  # poll fixture: per-PR data keyed by PR number
        fx = dict(fx["by_pr"][a["number"]], viewer=fx["viewer"])
    viewer = {"login": fx["viewer"]}
    pr = {}
    if op == "PrReviseThreads":
        inner = firsts(q, "comments")
        nodes_src = page(fx["threads"], firsts(q, "reviewThreads"), cursor)
        nodes = []
        for t in nodes_src["nodes"]:
            t2 = {k: v for k, v in t.items() if k != "comments"}
            t2["comments"] = page(t["comments"], inner, None)
            nodes.append(t2)
        pr = {"reviewThreads": {"pageInfo": nodes_src["pageInfo"], "nodes": nodes}}
    elif op == "PrReviseThreadComments":
        t = next(t for t in fx["threads"] if t["id"] == a["threadId"])
        return emit({"data": {"node": {"comments": page(t["comments"], firsts(q, "comments"), cursor)}}})
    elif op == "PrReviseReviews":
        pr = {"reviews": page(fx["reviews"], firsts(q, "reviews"), cursor)}
    elif op == "PrReviseComments":
        pr = {"comments": page(fx["comments"], firsts(q, "comments"), cursor)}
    else:
        sys.stderr.write("fake gh: unknown op %s\n" % op)
        return 2
    return emit({"data": {"viewer": viewer, "repository": {"pullRequest": pr}}})


sys.exit(main())
