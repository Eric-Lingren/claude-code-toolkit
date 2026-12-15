#!/usr/bin/env python3
"""Detection poll for the pr-revise watcher: decide, per PR, whether a run should start.

What: lists the viewer's open PRs (GraphQL through gh, default account, every page followed:
nothing is capped), reads each PR with collect.fetch_pr (also fully paginated), classifies
every comment-like node by its GitHub node ID, and returns one decision per PR:
  {"pr", "decision": "start" | "wait" | "ready" | "none", "reason", "ids", "ready_at"?}
It never launches anything; the watcher entrypoint acts on the decisions.

Approval-only: a bare human approval (no body, no comments, no open threads) starts no run.
It returns "ready" when GitHub's reviewDecision is APPROVED (so one approval of two required
is not ready; this reviewDecision rule was proposed and not confirmed: call it out in the PR).
poll() then adds a row to the ready queue (ready_queue.py, kept until the PR is no longer open),
fires one banner through an injectable notifier, and marks notify-only repos (no policy entry
or no local checkout) on the row.

Signals (new node IDs only; state remembers every ID it has judged):
  done-signals, start on the next tick: human CHANGES_REQUESTED review, human APPROVED review
    with a body or alongside open feedback,
    human PR-level comment (COMMENTED review with a body, or a conversation comment) once the
    cheap actionability check says it is actionable (otherwise silent, decision none).
  inline signals, start only after QUIET_SECONDS (20 min) with no new inline signal on that PR:
    human inline comments, bot inline comments (Cursor Bugbot, Metronaut, any bot), the
    viewer's own thread starters judged actionable by the same cheap check, and a lone human
    COMMENTED review with an empty body (its inline comments are work in flight). The clock is
    per PR and any new inline signal resets it. The clock starts at the newest new inline
    signal's GitHub created time (reviews: submittedAt), capped at now; a missing or invalid time
    falls back to now (slower, safe). Decision is wait until it elapses.
  non-triggers: bot reviews, bot PR-level comments, the viewer's own PR-level comments (notes,
    bugbot run comments), the viewer's replies in other people's threads, re-requesting review
    (never read).

Cheap actionability check: injectable `actionable(item) -> bool`. Default reads env
PR_REVISE_ACTIONABLE ("yes"/"no"; unset means yes) so tests never call a model; a later
slice wires the real model call.

updatedAt skip: the PR list already carries each PR's updatedAt (no extra call). A PR is not
re-read (three paginated GraphQL reads) while its updatedAt and reviewDecision equal the values
stored at the last full read, nothing is pending, and the last full read is under
FULL_REFRESH_SECONDS old. New reviews, comments and threads bump updatedAt, so they are not
skipped; the age cap bounds any signal that does not. A missing updatedAt never skips.
Folding the three reads into one query was not done: it would break the paginated reads.

State: <STATE_DIR>/poll-state.json: {pr: {"seen": [ids], "pending": [ids], "clock": epoch,
"updated_at", "review_decision", "checked", "ready"}}; the last four are optional (old files load).
Cleanup: after a complete open-PR list, keys for PRs no longer open are dropped; seen is trimmed
to ids still on the PR, only for a PR read this tick (a skipped PR keeps its seen untouched).
Test hooks: PR_REVISE_WATCHER_GH replaces gh, PR_REVISE_WATCHER_NOW (epoch or ISO) is the
clock, PR_REVISE_WATCHER_HOME relocates state.

Usage: poll.py [--hostname HOST] [--dry-run]   prints the decisions as JSON.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import atomic_json  # noqa: E402
import collect  # noqa: E402
import ledger  # noqa: E402
import ready_queue  # noqa: E402
from author_kit import is_bot  # noqa: E402  (watcher-core, on sys.path via config)

QUIET_SECONDS = 20 * 60
# updatedAt skip: a PR whose updatedAt and reviewDecision match the last full read is not
# re-read, but never for longer than this, so a signal that fails to bump updatedAt (resolving a
# thread, say) is still seen within a bounded delay.
FULL_REFRESH_SECONDS = 15 * 60

Q_PRS = """
query PrRevisePrs($cursor: String) {
  viewer { login }
  search(query: "is:pr is:open author:@me archived:false", type: ISSUE, first: 100, after: $cursor) {
    %s
    nodes { ... on PullRequest { number url title reviewDecision updatedAt repository { nameWithOwner } } }
  }
}
""" % collect.PAGE_INFO


def now_epoch():
    raw = os.environ.get("PR_REVISE_WATCHER_NOW")
    if not raw:
        return datetime.now(timezone.utc).timestamp()
    try:
        return float(raw)
    except ValueError:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()


def default_actionable(item):
    return os.environ.get("PR_REVISE_ACTIONABLE", "yes").lower() != "no"


def state_path():
    return os.path.join(ledger.state_dir(), "poll-state.json")


def load_state():
    try:
        with open(state_path()) as fh:
            return json.load(fh)
    except FileNotFoundError:
        return {}


def save_state(state):
    d = ledger.state_dir()
    os.makedirs(d, exist_ok=True)
    atomic_json.write_json(state_path(), state, prefix=".poll-", sort_keys=True, trailing_newline=True)


def list_pr_nodes(hostname=None):
    """Every open PR the viewer authored, all pages: [(repo, number, url, reviewDecision, title)]."""
    out = []
    cursor = None
    while True:
        data = collect.gh_graphql(Q_PRS, {"cursor": cursor}, hostname)
        conn = data["search"]
        out += [(n["repository"]["nameWithOwner"], n["number"], n.get("url"),
                 n.get("reviewDecision"), n.get("title"), n.get("updatedAt"))
                for n in conn["nodes"] if n and "number" in n]
        if not conn["pageInfo"]["hasNextPage"]:
            return out
        cursor = conn["pageInfo"]["endCursor"]


def list_prs(hostname=None):
    return [(repo, n) for repo, n, *_rest in list_pr_nodes(hostname)]


def signals(pr, seen, actionable):
    """Classify nodes whose IDs are not in `seen`.

    Returns (done, inline, judged, approvals) ID lists. approvals are bare human approvals
    (APPROVED, empty body); poll_pr decides whether they are a done-signal or just "ready"."""
    me = pr["viewer"]
    done, inline, judged, approvals = [], [], [], []

    def fresh(node_id):
        if node_id in seen:
            return False
        judged.append(node_id)
        return True

    for r in pr["reviews"]:
        if not fresh(r["id"]):
            continue
        login, typ = collect._author(r)
        if login == me or is_bot(login, typ):
            continue
        state = r.get("state")
        body = (r.get("body") or "").strip()
        if state == "APPROVED" and not body:
            approvals.append(r["id"])
        elif state in ("CHANGES_REQUESTED", "APPROVED"):
            done.append(r["id"])
        elif state == "COMMENTED":
            if not body:
                inline.append(r["id"])  # lone human COMMENTED review: work in flight
            elif actionable({"kind": "review", "id": r["id"], "body": body, "author": login}):
                done.append(r["id"])
    for c in pr["comments"]:
        if not fresh(c["id"]):
            continue
        login, typ = collect._author(c)
        if login == me or is_bot(login, typ):
            continue
        if actionable({"kind": "pr-comment", "id": c["id"], "body": c.get("body") or "",
                       "author": login}):
            done.append(c["id"])
    for t in pr["threads"]:
        if t.get("isResolved"):
            continue
        for idx, c in enumerate(t["comments"]):
            if not fresh(c["id"]):
                continue
            login, _ = collect._author(c)
            if login == me:
                # Only the viewer's own thread starters count; replies in others' threads never do.
                if idx == 0 and actionable({"kind": "own-thread", "id": c["id"],
                                            "body": c.get("body") or "", "author": login,
                                            "path": t.get("path")}):
                    inline.append(c["id"])
                continue
            inline.append(c["id"])
    return done, inline, judged, approvals


def _human_approvals(pr):
    """IDs of the APPROVED reviews written by someone other than the viewer or a bot."""
    out = []
    for r in pr["reviews"]:
        login, typ = collect._author(r)
        if r.get("state") == "APPROVED" and login != pr["viewer"] and not is_bot(login, typ):
            out.append(r["id"])
    return out


def reviewers(pr, ids):
    """Sorted logins of whoever wrote the nodes in ids (reviews, PR comments, thread comments)."""
    wanted, found = set(ids), set()
    nodes = list(pr["reviews"]) + list(pr["comments"]) + [c for t in pr["threads"] for c in t["comments"]]
    for node in nodes:
        if node.get("id") in wanted:
            login, _ = collect._author(node)
            if login:
                found.add(login)
    return sorted(found)


def _parse_time(raw):
    """GitHub ISO timestamp to epoch, or None when missing or unparseable."""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def quiet_clock(pr, ids, now):
    """Start of the quiet window for new inline signals `ids`: the newest GitHub created time,
    capped at now. A signal with a missing or unparseable time counts as now, which only lengthens
    the wait (the safe direction)."""
    wanted = set(ids)
    nodes = list(pr["reviews"]) + [c for t in pr["threads"] for c in t["comments"]]
    newest = None
    for node in nodes:
        if node.get("id") not in wanted:
            continue
        ts = _parse_time(node.get("createdAt") or node.get("submittedAt"))
        ts = now if ts is None else min(ts, now)
        newest = ts if newest is None else max(newest, ts)
    return now if newest is None else newest


def trim_seen(seen, pr):
    """Keep only seen ids whose node is still on the PR (deleted comments drop out). Every node
    still present stays, resolved threads included, so nothing already judged is re-signalled."""
    present = {n.get("id") for n in list(pr["reviews"]) + list(pr["comments"])}
    present.update(c.get("id") for t in pr["threads"] for c in t["comments"])
    out, done = [], set()
    for i in seen:
        if i in present and i not in done:
            done.add(i)
            out.append(i)
    return out


def prune_state(state, nodes):
    """Drop poll-state keys (seen, pending, skip fields) for PRs absent from a successful open-PR
    list. Callers only pass `nodes` after list_pr_nodes returned in full (it raises otherwise)."""
    open_keys = {"%s#%s" % (r, n) for r, n, *_rest in nodes}
    for key in [k for k in state if k not in open_keys]:
        del state[key]


def can_skip(entry, now, updated_at, review_decision):
    """True when nothing observable moved since the last full read of this PR."""
    checked = entry.get("checked")
    return bool(updated_at and checked is not None
                and entry.get("updated_at") == updated_at
                and entry.get("review_decision") == review_decision
                and not entry["pending"]
                and 0 <= now - checked < FULL_REFRESH_SECONDS)


def poll_pr(repo, number, state, now, actionable, hostname=None, review_decision=None,
            updated_at=None):
    """Decide for one PR. An approval-only PR (no comments, no open threads) returns "ready"
    when GitHub's reviewDecision is APPROVED (so one approval of two required is not ready),
    otherwise "none"; it never starts a run."""
    key = "%s#%s" % (repo, number)
    entry = state.setdefault(key, {"seen": [], "pending": [], "clock": None})
    if can_skip(entry, now, updated_at, review_decision):
        if entry.get("ready"):
            return {"pr": key, "decision": "ready", "reason": "approved", "ids": []}
        return {"pr": key, "decision": "none", "reason": "no-new-signal", "ids": []}
    d = _decide(key, entry, repo, number, now, actionable, hostname, review_decision)
    entry["updated_at"], entry["review_decision"], entry["checked"] = updated_at, review_decision, now
    entry["ready"] = d["decision"] == "ready"
    return d


def _decide(key, entry, repo, number, now, actionable, hostname, review_decision):
    pr = collect.fetch_pr(repo, number, hostname)
    done, inline, judged, approvals = signals(pr, set(entry["seen"]), actionable)
    open_threads = any(not t.get("isResolved") for t in pr["threads"])
    if approvals and (open_threads or inline or entry["pending"]):
        done = approvals + done  # approval alongside open feedback is work to do
    elif approvals and done:
        done = approvals + done
    entry["seen"] = trim_seen(entry["seen"] + judged, pr)
    if inline:
        entry["pending"] += inline
        # Any new inline signal resets the per-PR clock, measured from the newest signal's
        # GitHub created time (capped at now), not from when this poll noticed it.
        entry["clock"] = max(quiet_clock(pr, inline, now), entry["clock"] or 0)
    if done:
        ids = done + entry["pending"]
        entry["pending"], entry["clock"] = [], None
        return {"pr": key, "decision": "start", "reason": "done-signal", "ids": ids,
                "reviewers": reviewers(pr, ids)}
    if entry["pending"]:
        ready_at = entry["clock"] + QUIET_SECONDS
        if now >= ready_at:
            ids = entry["pending"]
            entry["pending"], entry["clock"] = [], None
            return {"pr": key, "decision": "start", "reason": "inline-quiet", "ids": ids,
                    "reviewers": reviewers(pr, ids)}
        return {"pr": key, "decision": "wait", "reason": "inline-quiet-wait",
                "ids": list(entry["pending"]), "ready_at": ready_at}
    approvals = _human_approvals(pr)
    if review_decision == "APPROVED" and not open_threads and approvals:
        return {"pr": key, "decision": "ready", "reason": "approved", "ids": [],
                "reviewers": reviewers(pr, approvals)}
    return {"pr": key, "decision": "none",
            "reason": "non-trigger" if judged else "no-new-signal", "ids": []}


def default_notifier(title, message, url):
    """Banner through the shared alert kit; failures never raise (a tick must not die)."""
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "..", "watcher-core"))
    import alert_kit
    import config
    here = os.path.dirname(os.path.abspath(__file__))
    spec = alert_kit.AlertSpec(
        env_prefix="PR_REVISE_WATCHER", workspace_title=config.WORKSPACE_TITLE,
        legacy_workspace_titles=config.LEGACY_WORKSPACE_TITLES,
        group="pr-revise-ready", pill_key="pr-revise", pill_icon="checkmark.circle",
        pill_color="#34C759", ready_states=("ready",),
        notify_default=os.path.normpath(os.path.join(here, "..", "notify", "notify.sh")),
        banner_actions=os.path.join(here, "banner_actions.py"))
    alert_kit.banner(spec, title, message, alert_kit.find_workspace(spec), actionable=True)


def poll(hostname=None, now=None, actionable=None, dry_run=False, notifier=None,
         policy_path=None, exists=None):
    """One tick. Ready PRs get a queue row and one banner (notifier(title, message, url));
    rows whose PR is no longer open (merged or closed) are removed. dry_run touches nothing."""
    now = now_epoch() if now is None else now
    actionable = actionable or default_actionable
    notifier = notifier or default_notifier
    exists = exists or os.path.isdir
    state = load_state()
    nodes = list_pr_nodes(hostname)
    decisions = []
    for repo, n, url, review_decision, title, updated_at in nodes:
        d = poll_pr(repo, n, state, now, actionable, hostname, review_decision, updated_at)
        if title:
            d["title"] = title
        d["review_decision"] = review_decision
        decisions.append(d)
        if d["decision"] == "ready" and not dry_run:
            mode = ready_queue.eligible(repo, policy_path, exists)
            if ready_queue.add(repo, n, url, mode, now):
                note = " (notify only, no local checkout)" if mode == "notify-only" else ""
                d["notified"] = True
                try:
                    notifier("PR #%s ready to merge" % n, "%s%s" % (repo, note), url)
                except Exception:  # noqa: BLE001
                    pass
    if not dry_run:
        ready_queue.prune_to_open(["%s#%s" % (r, n) for r, n, *_rest in nodes])
        prune_state(state, nodes)
        save_state(state)
    return decisions


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--hostname")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        decisions = poll(args.hostname, dry_run=args.dry_run)
    except (RuntimeError, KeyError) as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    json.dump(decisions, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
