#!/usr/bin/env python3
"""The 🐝 Revise Queue pane: your open PRs with review feedback the watcher is handling.

One row per PR, as a table (watcher-core/view_kit):
  #         pick number on ready rows (Enter or the number opens /pr-revise there)
  REVIEWER  who wrote the comments this round handles (every PR here is yours)
  STATE     queued (comments waiting for a run) | running | ready (packet waiting for
            /pr-revise) | failed | approved (GitHub says approved, no packet waiting).
            Reviewed, cancelled and idle PRs that are not approved are hidden.
  WAITED    time in the current state.
  TITLE     the PR title.
  RESULT    (last column) ready: the packet's piles ("4 fix · 1 ask · 2 drop"). running:
            "+N new" when more comments arrived mid-run (they wait for the next round).
            A PR approved with work left leads with "approved" ("approved · 1 fix · 0 ask · 0 drop").
            An approved row reads "no changes to make".

CLI (runs-view.sh redraws it in a loop with fresh code each time):
  runs_view.py [--message TEXT]   render, keep the workspace pinned, update the pill
  runs_view.py --pick LINE        act on a typed line: Enter or 1-9 opens that ready row
  runs_view.py --take-requests    open the PRs a clicked banner queued; prints what happened
                                  (nothing when no request is waiting)
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

import config  # first: puts the shared core on sys.path
import open_request_kit  # noqa: E402
import packet_status  # noqa: E402
import view_kit  # noqa: E402

HEADER = ("#", "REVIEWER", "PR", "STATE", "WAITED", "TITLE", "RESULT")
HINT_READY = ("Next: press Enter to open the oldest ready packet in /pr-revise, or type its "
              "number and Enter. It opens in its own workspace.")
HINT_WAIT = "Runs are headless. A banner fires when a packet is ready."
CHECKS = (f"The watcher checks your open PRs for review comments every "
              f"{config.POLL_INTERVAL_MINUTES} minutes during office hours.")
HELP = "Shortcuts: Enter (oldest ready), 1-9 (ready row by number), ? (help)."
HELP_TEXT = """Revise Queue states:
  queued   new review comments are waiting for a run
  running  Claude is working through them headless. "+N new" in RESULT: more arrived
           mid-run and wait for the next round
  ready    the packet is ready. RESULT counts fixes made, items that need you (ask) and
           comments it chose to drop. Open it to review, push and reply
  failed   the run failed. It retries once on the next tick. A banner names the reason
  approved a reviewer approved it and nothing is left to change. Nothing to open here
Rows leave once you confirm the packet in /pr-revise, or when the PR closes. Approved rows stay
until the PR merges or closes."""
REFUSED = "Only Enter, a ready number (1-9) and ? work here."


def load_prs():
    try:
        with open(config.STATE_PATH, encoding="utf-8") as fh:
            return json.load(fh).get("prs", {})
    except (OSError, ValueError):
        return {}


def unreviewed_keys():
    try:
        return {f"{e['repo']}#{e['pr']}" for e in packet_status.unreviewed()}
    except (OSError, ValueError, KeyError):
        return set()


def piles(request_id):
    try:
        path = os.path.join(config.pipeline_dir(os.path.join(config.RUNS_DIR, request_id)), "run.json")
        with open(path, encoding="utf-8") as fh:
            return json.load(fh).get("piles") or {}
    except (OSError, ValueError, TypeError):
        return {}


def minutes_since(stamp, now):
    try:
        return int((now - datetime.fromisoformat(stamp)).total_seconds() // 60)
    except (TypeError, ValueError):
        return None


def rows(prs, ready_keys, now=None):
    """Shown rows, longest waiting first: dicts with key, rec, state, waited, and a pick
    number on ready rows."""
    now = now or datetime.now(timezone.utc)
    out = []
    for key, rec in prs.items():
        state = rec.get("state")
        if state in ("running", "failed"):
            shown = state
        elif rec.get("next_ids"):
            shown = "queued"
        elif state == "done" and key in ready_keys:
            shown = "ready"
        elif rec.get("approved"):
            shown = "approved"
        else:
            continue  # idle, cancelled, or a packet you already reviewed
        out.append({"key": key, "rec": rec, "state": shown,
                    "waited": minutes_since(rec.get("since"), now)})
    out.sort(key=lambda r: (-(r["waited"] or 0), r["key"]))
    for n, r in enumerate([r for r in out if r["state"] == "ready"][:view_kit.MAX_PICK], 1):
        r["pick"] = n
    return out


def result(row):
    rec = row["rec"]
    if row["state"] == "approved":
        return "no changes to make"
    parts = ["approved"] if rec.get("approved") else []
    if row["state"] == "ready":
        p = piles(rec.get("request_id"))
        parts += [f"{int(p.get(k) or 0)} {label}"
                  for k, label in (("fix", "fix"), ("ask", "ask"), ("ignore", "drop"))]
    elif row["state"] == "running" and rec.get("next_ids"):
        parts.append(f"+{len(rec['next_ids'])} new")
    return " · ".join(parts)


def reviewer(row):
    """First reviewer, plus a count of the rest: "@ana +1"."""
    rec = row["rec"]
    if row["state"] == "queued":
        names = rec.get("reviewers")
    else:
        names = rec.get("run_reviewers") or rec.get("reviewers")
    names = list(names or [])
    if not names:
        return ""
    return f"@{names[0]}" + (f" +{len(names) - 1}" if len(names) > 1 else "")


def render(shown, message=""):
    lines = [config.WORKSPACE_TITLE, "", CHECKS, ""]
    lines += view_kit.table(HEADER, [
        (r.get("pick", ""), reviewer(r), f"# {r['rec'].get('pr')}", r["state"],
         "" if r["waited"] is None else view_kit.fmt_wait(r["waited"]),
         r["rec"].get("title") or "", result(r)) for r in shown])
    if any(r["state"] == "ready" for r in shown):
        hint = HINT_READY
    else:
        hint = HINT_WAIT if any(r["state"] != "approved" for r in shown) else None
    lines += ["", ""] + ([hint, ""] if hint else []) + [HELP]
    if message:
        lines += ["", message.rstrip()]
    return "\n".join(lines)


def open_packet(row):
    """A cmux workspace in the PR worktree running /pr-revise <pr>, as a banner click does."""
    import alerts
    rec = row["rec"]
    if not rec.get("worktree"):
        return f"#{rec.get('pr')}: no worktree recorded for this run."
    if not os.path.isdir(rec["worktree"]):
        return f"#{rec['pr']}: {alerts.missing_worktree_message(rec['worktree'])}"
    try:
        p = subprocess.run(["sh", "-c", alerts.open_command(rec["worktree"], rec["pr"], rec.get("repo"),
                                                    rec.get("title"))],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return f"#{rec['pr']}: failed to open ({exc})"
    if p.returncode != 0:
        return f"#{rec['pr']}: failed to open ({(p.stderr or p.stdout).strip()})"
    return f"Opened /pr-revise {rec['pr']} in its own workspace."


def pick(line, shown):
    """Text to show under the table for one typed line."""
    if line.strip() == "?":
        return HELP_TEXT
    n = view_kit.pick_index(line)
    if n is None:
        return f"{line.strip()}: {REFUSED}"
    ready = [r for r in shown if r.get("pick")]
    if n > len(ready):
        return (f"{line.strip()}: no ready packet with that number." if line.strip()
                else "No packets ready yet.")
    return open_packet(ready[n - 1])


def request_row(selection, shown):
    """The ready row a banner click asked for (`Org/Repo#PR` or a bare PR number), or None.
    An empty selection means the oldest ready row."""
    ready = [r for r in shown if r["state"] == "ready"]
    if not selection:
        return ready[0] if ready else None
    for r in ready:
        if selection == r["key"] or selection == str(r["rec"].get("pr")):
            return r
    return None


def take_requests(shown, now=None):
    """Open every fresh request a banner click queued, through open_packet like a typed pick.
    Returns the message lines (a failed or unmatched open is reported, not dropped); stale
    requests are discarded by the kit."""
    out = []
    for selection in open_request_kit.take(config.STATE_DIR, now=now):
        row = request_row(selection, shown)
        if row is None:
            out.append(f"{selection or 'oldest ready'}: no ready packet to open "
                       "(already reviewed, or no longer ready).")
        else:
            out.append(open_packet(row))
    return out


def keep_workspace(prs, shown=()):
    """Inside cmux the socket is reachable (launchd's is not), so the view keeps the
    workspace pinned in place and its pill current. It never creates one (see workspace.py).
    Never fails the redraw."""
    try:
        import alerts
        import workspace
        workspace.ensure(create=False)
        alerts.update_pill(sum(1 for r in prs.values() if r.get("state") == "running"))
        alerts.update_ready_pill(sum(1 for r in shown if r["state"] in ("ready", "approved")))
    except Exception:  # noqa: BLE001
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--message", default="")
    ap.add_argument("--pick")
    ap.add_argument("--take-requests", action="store_true")
    args = ap.parse_args(argv)
    prs = load_prs()
    shown = rows(prs, unreviewed_keys())
    if args.take_requests:
        print("\n".join(take_requests(shown)))
        return 0
    if args.pick is not None:
        print(pick(args.pick, shown))
        return 0
    print(render(shown, args.message))
    keep_workspace(prs, shown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
