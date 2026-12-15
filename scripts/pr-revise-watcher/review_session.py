#!/usr/bin/env python3
"""review_session.py - state driver for the live /pr-revise review over a validated packet.

Every mechanical part of the review lives here so scripted answers can drive it; the skill
(skills/pr-revise/SKILL.md) only talks to the user. All subcommands print one JSON document and
need --repo Org/Repo --pr N.

  status                 finished packet? -> {"action": "review"} or {"action": "run_pipeline", ...}
                         plus the overview (who commented, per-round counts, warnings, auto_fix)
  next                   the one next thing to show: an item, the dropped list, or the final check.
                         `display` is the ready-to-show text for the question (see display_* below)
  answer CID DECISION    keep|drop (Ask)  fix|decline|drop (Fix). Must be the item `next` returned.
         [--reply TEXT]  The decision row is written to the decision log at once; --reply edits the draft.
  pullback CID [--as keep|fix]
                         pull a dropped (Ignore) item back into the review; logs the decision.
  dropped-done           the user has looked at the dropped list
  edit-reply CID TEXT    replace a draft reply (checked with reply_check.py)
  switch-to-fix CID      turn a `keep` answer into an approved fix, for a reply that needs a commit
  fix-tasks              write a build-code task file for the approved fixes that have no commit
  fix-done CID --sha S [--tests TEXT]
                         record the commit build-code made for an approved Fix item
  check-repo             asserts the PR's base repo (gh) equals the origin remote (normalised);
                         prints both, exits 1 on mismatch or any lookup failure.
  final                  combined diff, all replies, test results, blockers. Needed before confirm.
  confirm                THE single push-and-post confirmation. Reverts declined fix commits, marks
                         the packets reviewed (packet_status), writes the relay task file and
                         prints the hand-off (gxpush, then relay). Never pushes or posts itself.

Rounds: every unreviewed packet of the PR is walked, lowest round first. Order is Ask, then Fix
(rounds ascending inside each), then the dropped list, then the final check.

Resume: decisions are in the decision log (decision_log.py), so a killed session re-runs `next`
and gets the first unanswered item. The few facts that are not decisions (dropped list seen, edited
replies, approved/finished fixes, final shown, confirmed) are in the sidecar
<STATE_DIR>/review-sessions/<repo>-<pr>.json.

Relay hand-off (documented in skills/relay/SKILL.md "Pre-approved task files"): confirm writes
<run_dir>/relay-tasks.json, a schema-v2 task file. Each kept Fix item is a `code` task already done
with its fix commit; every posted reply is a `reply` task (reply_body, reply_url, thread_id,
thread_id_type, thread_database_id), blocked_by its code task for Fix items. No /to-seed in between.

Env: PR_REVISE_WATCHER_HOME relocates state (runs, index, decision log, sidecar);
PR_REVISE_LOG_LEARNING replaces the learning writer for override rows (tests).
Exit codes: 0 ok, 1 refused (wrong item, blocked, bad state), 2 bad arguments.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import textwrap
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import atomic_json  # noqa: E402
import config  # noqa: E402
import cli_kit  # noqa: E402  (watcher-core, on sys.path via config)
import benchmark  # noqa: E402
import decision_log  # noqa: E402
import fixes  # noqa: E402
import safety_monitor  # noqa: E402
import packet_status  # noqa: E402
import reply_check  # noqa: E402
import switch  # noqa: E402

ALLOWED = {"ask": ("fix", "keep", "drop"), "fix": ("fix", "decline", "drop"), "ignore": ("keep", "fix")}
REJECTED = ("decline", "drop")
PILE_ORDER = {"ask": 0, "fix": 1}


class Refused(Exception):
    """The request cannot be honoured in the current state (exit 1)."""


# --- discovery ---------------------------------------------------------------------------------


def _load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def _index_path():
    return os.path.join(config.STATE_DIR, "review-sessions", "run-index.json")


def _load_run_index():
    """The run.json summary cache {run dir name: entry}. A cache only: missing, corrupt or
    wrongly shaped means empty, and every entry is re-checked against run.json's stat signature."""
    idx = _load_json(_index_path())
    if not isinstance(idx, dict) or not isinstance(idx.get("runs"), dict):
        return {}
    return {k: v for k, v in idx["runs"].items() if isinstance(v, dict)}


def _save_run_index(runs):
    """Best effort: a writer that cannot take the lock simply skips, the next call rebuilds."""
    path = _index_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return
            atomic_json.write_json(path, {"version": 1, "runs": runs})
    except OSError:
        pass


def _run_summary(run_json_path):
    """(signature, summary) of a run.json, or None when it is absent. Parsed once per change."""
    try:
        st = os.stat(run_json_path)
    except OSError:
        return None
    sig = [st.st_mtime_ns, st.st_size]
    run = _load_json(run_json_path)
    if not isinstance(run, dict):
        return {"sig": sig}
    return {"sig": sig, "repo": run.get("repo"), "pr": str(run.get("pr")),
            "status": run.get("status"), "packet_path": run.get("packet_path"),
            "started": run.get("started") or ""}


def _runs(repo, pr):
    """Done run dirs of this PR, newest last: [(started, run_dir, run_json)].

    Run dirs are never pruned, so run.json is only parsed when its mtime/size differ from the
    cached summary in run-index.json; the full run.json is read just for this PR's done runs."""
    out = []
    try:
        names = sorted(os.listdir(config.RUNS_DIR))
    except OSError:
        return out
    cached = _load_run_index()
    fresh, changed = {}, set(cached) != set(names)
    for n in names:
        d = config.pipeline_dir(os.path.join(config.RUNS_DIR, n))  # watcher runs write to <rid>/out
        path = os.path.join(d, "run.json")
        ent = cached.get(n)
        try:
            st = os.stat(path)
            sig = [st.st_mtime_ns, st.st_size]
        except OSError:
            changed = changed or n in cached
            continue
        if not (ent and ent.get("sig") == sig):
            ent = _run_summary(path)
            changed = True
            if ent is None:
                continue
        fresh[n] = ent
        if (ent.get("repo") == repo and ent.get("pr") == str(pr) and ent.get("status") == "done"
                and ent.get("packet_path") and os.path.exists(ent["packet_path"])):
            run = _load_json(path)
            if run:
                out.append((run.get("started") or "", d, run))
    if changed:
        _save_run_index(fresh)
    return sorted(out, key=lambda t: t[0])


def _verified_collect(run_dir, expected_sha):
    """collect.json of a run, or {} when it does not match the hash the watcher recorded (the run
    dir is worker-writable, so reply_url/thread_id in it are untrusted until verified)."""
    path = os.path.join(run_dir, "collect.json")
    if not expected_sha:
        return {}
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return {}
    if hashlib.sha256(raw).hexdigest() != expected_sha:
        return {}
    return _load_json(path) or {}


def load_packets(repo, pr):
    """Finished, unreviewed packets of the PR, lowest round first: list of dicts."""
    unreviewed = {e.get("round"): e for e in packet_status.unreviewed()
                  if e.get("repo") == repo and str(e.get("pr")) == str(pr)}
    by_round = {}
    for _, d, run in _runs(repo, pr):
        by_round[run.get("round")] = (d, run)  # newest run of a round wins
    packets = []
    for rnd in sorted(r for r in unreviewed if r in by_round):
        d, run = by_round[rnd]
        packet = _load_json(run["packet_path"])
        if not packet:
            continue
        collect = _verified_collect(d, unreviewed[rnd].get("collect_sha256"))
        packets.append({"round": rnd, "run_dir": d, "run": run, "packet": packet,
                        "collect": collect,
                        "branch": unreviewed[rnd].get("branch")})
    return packets


# --- sidecar -------------------------------------------------------------------------------------


class Sidecar:
    def __init__(self, repo, pr):
        self.path = os.path.join(config.STATE_DIR, "review-sessions", f"{repo.replace('/', '__')}-{pr}.json")
        self.data = _load_json(self.path) or {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def put(self, key, value):
        self.data[key] = value
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.data, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    def put_in(self, key, sub, value):
        d = dict(self.data.get(key) or {})
        d[sub] = value
        self.put(key, d)


def _key(rnd, cid):
    return f"{rnd}:{cid}"


# --- session model -------------------------------------------------------------------------------


class Session:
    def __init__(self, repo, pr, worktree=None):
        self.repo, self.pr = repo, str(pr)
        self.worktree = worktree or os.getcwd()
        self.pr_key = f"{repo}#{pr}"
        self.packets = load_packets(repo, pr)
        self.side = Sidecar(repo, pr)
        self.rounds = [p["round"] for p in self.packets]
        self.rounds_key = ",".join(str(r) for r in self.rounds)
        self._decisions = {}
        self.items = []
        for p in self.packets:
            self._decisions[p["round"]] = {r["comment_id"]: r for r in
                                           decision_log.read(None, self.pr_key, p["round"])}
            commits = {c["comment_id"]: c["sha"]
                       for c in ((p["run"].get("fixes") or {}).get("commits") or [])}
            by_cid = {i.get("id"): i for i in (p["collect"].get("items") or [])}
            for idx, rec in enumerate(p["packet"]["records"]):
                it = dict(rec, round=p["round"], idx=idx, source=by_cid.get(rec["comment_id"]) or {},
                          pr_key=self.pr_key)
                sha = commits.get(rec["comment_id"]) or (self.side.get("fix_done") or {}).get(
                    _key(p["round"], rec["comment_id"]), {}).get("sha")
                it["commit"] = sha
                self.items.append(it)

    # decisions
    def decision(self, it):
        row = self._decisions[it["round"]].get(it["comment_id"])
        if row and (self.side.get("switched_to_fix") or {}).get(_key(it["round"], it["comment_id"])):
            return dict(row, decision="fix")
        return row

    def reply_body(self, it):
        return (self.side.get("reply_edits") or {}).get(_key(it["round"], it["comment_id"]),
                                                       it.get("draft_reply") or "")

    def stale(self, it):
        """A demoted Fix's old draft, until the user supplies a replacement. So is a reply written
        before `fix` was answered on a demoted Fix: it says no change was made, and now one is."""
        key = _key(it["round"], it["comment_id"])
        if (self.side.get("reply_outdated") or {}).get(key):
            return True
        return bool(it.get("draft_stale")) and key not in (self.side.get("reply_edits") or {})

    def check_reply(self, it):
        return reply_check.check(self.reply_body(it), it["author"], it["pile"], it["comment"],
                                 stale=self.stale(it))

    def allowed(self, it):
        return list(ALLOWED[it["pile"]])

    def queue(self):
        """Ask then Fix, rounds ascending inside each."""
        q = [i for i in self.items if i["pile"] in PILE_ORDER]
        return sorted(q, key=lambda i: (PILE_ORDER[i["pile"]], i["round"], i["idx"]))

    def pending(self):
        return [i for i in self.queue() if self.decision(i) is None]

    def dropped(self):
        return [i for i in self.items if i["pile"] == "ignore"]

    def pulled_back(self):
        return [i for i in self.dropped() if self.decision(i)]

    def resolve(self, cid, round_=None, want_undecided=False):
        cands = [i for i in self.items if i["comment_id"] == cid and (round_ is None or i["round"] == round_)]
        if want_undecided:
            cands = [i for i in cands if self.decision(i) is None] or cands
        if not cands:
            raise Refused(f"comment {cid} is not in the unreviewed packets of {self.pr_key}")
        return cands[0]

    def fix_mode(self, it):
        return "committed" if it.get("commit") else "plan"

    def approved_unfinished(self):
        out = []
        for i in self.items:
            d = self.decision(i)
            if d and d["decision"] == "fix" and not i.get("commit"):
                out.append(i)
        return out

    def write_decision(self, it, decision):
        row = decision_log.append({
            "pr": self.pr_key, "round": it["round"], "comment_id": it["comment_id"],
            "comment": it.get("comment") or "", "pile": it["pile"], "decision": decision,
            "rule_id": it["rule_id"], "rules_version": it["rules_version"]})
        self._decisions[it["round"]][it["comment_id"]] = row
        try:
            benchmark.record_reviewed(row)  # each review adds a labeled case; never blocks the review
        except Exception as exc:  # noqa: BLE001
            print(f"benchmark capture failed: {exc}", file=sys.stderr)
        try:
            safety_monitor.run()  # pause promptly; a monitor problem never blocks the review
        except Exception as exc:  # noqa: BLE001
            print(f"safety monitor failed: {exc}", file=sys.stderr)
        return row


# --- views ---------------------------------------------------------------------------------------


def _view(s, it):
    src = it.get("source") or {}
    v = {"comment_id": it["comment_id"], "round": it["round"], "pile": it["pile"],
         "author": it["author"], "comment": it["comment"], "url": src.get("url"),
         "path": src.get("path"), "line": src.get("line"), "evidence": it["evidence"],
         "draft_reply": s.reply_body(it),
         "reply_violations": s.check_reply(it),
         "promises_work": reply_check.promises_work(s.reply_body(it)) and not it.get("commit"),
         "allowed": s.allowed(it)}
    if it.get("demoted_fix"):
        v["demoted_fix"] = True
        v["draft_stale"] = s.stale(it)
        v["fix_not_applied"] = "No edit was applied for this comment. Answer fix to apply it in this session."
        if it.get("failed_fix_commit"):
            v["failed_fix_commit"] = it["failed_fix_commit"]
    if it["pile"] == "fix":
        v["fix_mode"] = s.fix_mode(it)
        if v["fix_mode"] == "committed":
            v["commit"] = it["commit"]
        else:
            v["plan"] = {"summary": "; ".join(it["evidence"][-2:]), "comment": it["comment"],
                         "path": src.get("path"), "line": src.get("line"),
                         "applied_via": "build-code, only after you approve"}
    return v


def overview(s):
    rounds = []
    warnings = []
    for p in s.packets:
        recs = p["packet"]["records"]
        rounds.append({
            "round": p["round"], "comments": len(recs),
            "authors": sorted({r["author"] for r in recs}),
            "piles": {k: sum(1 for r in recs if r["pile"] == k) for k in ("ask", "fix", "ignore")},
            "fixes": {k: v for k, v in (p["run"].get("fixes") or {}).items()
                      if k in ("status", "reason", "asked")}})
        for f in p["run"].get("failures") or []:
            w = f"round {p['round']}: {f.get('step')} failed"
            if f.get("comment_id"):
                w += f" on {f['comment_id']}"
            warnings.append(f"{w}: {f.get('error')}")
        for r in recs:
            for ev in r["evidence"]:
                if "couldn't verify" in ev:
                    warnings.append(f"round {p['round']}: {r['comment_id']} {ev}")
    auto_fix = switch.get(s.repo, "auto_fix")
    if auto_fix == switch.PAUSED:
        warnings.append("auto_fix is paused: Fix items show the plan first and are applied through "
                        "build-code after you approve")
    return {"authors": sorted({r["author"] for p in s.packets for r in p["packet"]["records"]}),
            "rounds": rounds, "warnings": warnings, "auto_fix": auto_fix}


# --- display text ----------------------------------------------------------------------------------
# What the user reads at each question. It is built here, not composed by the model, because a
# session can answer with thinking blocks only and tool output is collapsed: without this the user
# gets a bare "which decision?" prompt. The skill puts it in the AskUserQuestion `question` field,
# which renders in full (an option preview clips long cards; message text can be skipped).

DISPLAY_WIDTH = 72
DISPLAY_DIFF_LINES = 60


def _fill(text, indent="  "):
    return "\n".join(textwrap.fill(line, DISPLAY_WIDTH, initial_indent=indent, subsequent_indent=indent,
                                   break_long_words=False, break_on_hyphens=False)  # URLs stay whole
                     if line.strip() else "" for line in (text or "").splitlines())


def _where(src):
    return f"{src.get('path')}:{src.get('line')}" if src.get("path") else "PR conversation"


def _overview_lines(s):
    ov = overview(s)
    lines = [f"Round {r['round']}: {r['comments']} comment(s) from {', '.join(r['authors'])} "
             f"(ask {r['piles']['ask']}, fix {r['piles']['fix']}, ignore {r['piles']['ignore']})"
             for r in ov["rounds"]]
    return lines + [f"WARNING: {w}" for w in ov["warnings"]]


def display_item(s, it, remaining):
    v = _view(s, it)
    lines = _overview_lines(s) + ["", f"{it['pile'].upper()} item, {remaining} left, round {it['round']}",
                                  f"{it['author']} on {_where(it.get('source') or {})}"]
    if v["url"]:
        lines.append(v["url"])
    if v.get("fix_not_applied"):
        lines += ["", v["fix_not_applied"]]
    lines += ["", "Comment:", _fill(it["comment"]), "", "Evidence:"]
    lines += [_fill(f"- {e}") for e in it["evidence"]]
    if v.get("commit"):
        lines += ["", f"Fix commit: {v['commit']}"]
    if v.get("plan"):
        lines += ["", "Plan:", _fill(v["plan"]["summary"])]
    lines += ["", "Draft reply:", _fill(v["draft_reply"]) or "  (none)"]
    if v["promises_work"]:
        lines += ["", "This reply promises a change. Answer fix so it posts with the commit,",
                  "or reword it before keep."]
    if v["reply_violations"]:
        lines += ["", "Reply problems: " + ", ".join(x["rule"] for x in v["reply_violations"])]
    return "\n".join(lines)


def display_dropped(s):
    lines = ["Dropped: no reply unless you pull one back."]
    for it in s.dropped():
        reason = "; ".join(it["evidence"][-2:])
        lines += ["", f"{it['author']} on {_where(it.get('source') or {})} ({it['comment_id']})",
                  _fill(it["comment"]), _fill(f"Why: {reason}")]
    return "\n".join(lines if s.dropped() else ["Nothing was dropped."])


def display_final(out):
    lines = []
    if out["blockers"]:
        lines += ["BLOCKED:"] + [_fill(f"- {b}") for b in out["blockers"]] + [""]
    diff = out["combined_diff"].splitlines()
    lines += ["Diff:"] + diff[:DISPLAY_DIFF_LINES]
    if len(diff) > DISPLAY_DIFF_LINES:
        lines.append(f"... {len(diff) - DISPLAY_DIFF_LINES} more lines")
    lines += ["", f"Replies to post ({len(out['replies'])}):"]
    for r in out["replies"]:
        lines += [f"{r['author']}: {r['reply_url']}", _fill(r["body"]), ""]
    lines += ["Tests:"] + [f"  {t['comment_id']}: {t['result']}" for t in out["tests"]]
    if not out["tests"]:
        lines.append("  (no fixes)")
    if out["will_revert"]:
        lines += ["", "Will revert: " + ", ".join(w["sha"][:10] for w in out["will_revert"])]
    return "\n".join(lines)


def cmd_status(s):
    if not s.packets:
        return {"action": "run_pipeline", "reason": "no finished unreviewed packet",
                "command": f"python3 {HERE}/pipeline.py run --repo {s.repo} --pr {s.pr}"}
    return {"action": "review", "pr": s.pr_key, "rounds": s.rounds, "overview": overview(s),
            "pending": len(s.pending())}


def cmd_next(s):
    if not s.packets:
        raise Refused("no finished unreviewed packet; run `status`")
    pend = s.pending()
    if pend:
        return {"stage": "item", "remaining": len(pend), "item": _view(s, pend[0]),
                "display": display_item(s, pend[0], len(pend))}
    if not s.side.get("dropped_ack", {}).get(s.rounds_key):
        return {"stage": "dropped", "items": [
            dict(_view(s, i), reason="; ".join(i["evidence"][-2:]), pulled_back=bool(s.decision(i)))
            for i in s.dropped()], "display": display_dropped(s)}
    return {"stage": "final"}


def cmd_answer(s, cid, decision, reply=None, round_=None):
    pend = s.pending()
    it = s.resolve(cid, round_, want_undecided=True)
    if s.decision(it):
        raise Refused(f"{cid} is already answered ({s.decision(it)['decision']})")
    if not pend or (pend[0]["comment_id"], pend[0]["round"]) != (it["comment_id"], it["round"]):
        nxt = pend[0]["comment_id"] if pend else None
        raise Refused(f"items are answered one at a time in order; next is {nxt}")
    if it["pile"] not in PILE_ORDER or decision not in s.allowed(it):
        raise Refused(f"{decision!r} is not allowed for a {it['pile']} item "
                      f"(allowed: {', '.join(s.allowed(it) if it['pile'] in ALLOWED else ())})")
    if decision == "keep" and not it.get("commit") and reply_check.promises_work(
            s.reply_body(it) if reply is None else reply):
        raise Refused(f"{cid}: the reply promises a change with no commit; answer fix, or reword it with --reply")
    if reply is not None:
        _set_reply(s, it, reply)
    needs_reply = decision == "fix" and bool(it.get("demoted_fix")) and reply is None
    if needs_reply:
        s.side.put_in("reply_outdated", _key(it["round"], it["comment_id"]), True)
    s.write_decision(it, decision)
    return {"ok": True, "comment_id": cid, "decision": decision, "override": decision_log.is_override(
        it["pile"], decision), "needs_build_code": decision == "fix" and not it.get("commit"),
        "needs_new_reply": needs_reply, "remaining": len(s.pending())}


def _set_reply(s, it, text):
    viol = reply_check.check(text, it["author"], it["pile"], it["comment"])
    if viol:
        raise Refused("reply rejected by reply_check: " + "; ".join(f"{v['rule']}: {v['detail']}" for v in viol))
    key = _key(it["round"], it["comment_id"])
    s.side.put_in("reply_edits", key, text)
    s.side.put_in("reply_outdated", key, False)


def cmd_edit_reply(s, cid, text, round_=None):
    it = s.resolve(cid, round_)
    _set_reply(s, it, text)
    return {"ok": True, "comment_id": cid}


def cmd_pullback(s, cid, as_="keep", round_=None):
    it = s.resolve(cid, round_)
    if it["pile"] != "ignore":
        raise Refused(f"{cid} is in the {it['pile']} pile; only dropped (Ignore) items can be pulled back")
    if s.pending():
        raise Refused("finish the Ask and Fix items before pulling anything back from the dropped list")
    if s.decision(it):
        raise Refused(f"{cid} was already pulled back")
    if as_ not in ALLOWED["ignore"]:
        raise Refused("--as must be keep or fix")
    s.write_decision(it, as_)
    # A changed dropped list needs a fresh look at the (now longer) review.
    return {"ok": True, "pulled_back": _view(s, it), "decision": as_,
            "needs_build_code": as_ == "fix" and not it.get("commit")}


def cmd_dropped_done(s):
    if s.pending():
        raise Refused("answer every Ask and Fix item first")
    done = dict(s.side.get("dropped_ack") or {})
    done[s.rounds_key] = True
    s.side.put("dropped_ack", done)
    return {"ok": True}


# --- paused auto_fix: build-code ----------------------------------------------------------------


def cmd_switch_to_fix(s, cid, round_=None):
    """Turn a keep into an approved fix. The decision log holds one row per comment and ignores a
    second, so the change lives in the sidecar and Session.decision reads it from there."""
    it = s.resolve(cid, round_)
    d = s.decision(it)
    if not d or d["decision"] != "keep":
        raise Refused(f"{cid} has no keep answer to switch")
    s.side.put_in("switched_to_fix", _key(it["round"], it["comment_id"]), True)
    s.side.put_in("final_shown", s.rounds_key, False)  # the review changed: show it again before confirm
    return {"ok": True, "comment_id": cid, "decision": "fix", "needs_build_code": not it.get("commit")}


def cmd_fix_tasks(s):
    todo = s.approved_unfinished()
    if not todo:
        raise Refused("no approved Fix item is waiting for build-code")
    last = s.packets[-1]
    tasks = []
    for n, it in enumerate(todo, 1):
        src = it.get("source") or {}
        where = f" ({src['path']}:{src['line']})" if src.get("path") else ""
        said = f"\n\nThe reply to the reviewer says: {s.reply_body(it)}" if s.reply_body(it).strip() else ""
        attempt = (f"\n\nA background attempt is saved as commit {it['failed_fix_commit']}. Start from it with "
                   f"`git cherry-pick -n {it['failed_fix_commit']}`, then check it and run the tests."
                   if it.get("failed_fix_commit") else "")
        tasks.append({
            "id": f"T-{n:04d}", "title": f"Address review comment {it['comment_id']}"[:80], "type": "AFK",
            "description": f"Reviewer {it['author']} commented{where}: {it['comment']}\n\nPlan: "
                           + "; ".join(it["evidence"][-2:]) + said + attempt,
            "acceptance_criteria": [f"Test covers the reviewer's concern: {it['comment'][:120]}",
                                    "The change stays inside what the comment asks for"],
            "blocked_by": [], "status": "not_started", "branch": None, "pr": None, "task_type": "code"})
    doc = _task_doc(s, tasks)
    path = os.path.join(last["run_dir"], "fix-tasks.json")
    _write_json(path, doc)
    ids = {t["id"]: it["comment_id"] for t, it in zip(tasks, todo)}
    return {"task_file": path, "tasks": ids, "run": "build-code " + path,
            "then": "fix-done CID --sha SHA for each task"}


_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")


def _valid_sha(sha):
    """Refuse anything but a hex commit id, so no value can reach git as an option."""
    if not isinstance(sha, str) or not _SHA_RE.match(sha):
        raise Refused(f"invalid commit sha {str(sha)[:40]!r}: expected 7-40 lowercase hex characters")
    return sha


def cmd_fix_done(s, cid, sha, tests=None, round_=None):
    _valid_sha(sha)
    it = next((i for i in s.approved_unfinished() if i["comment_id"] == cid
               and (round_ is None or i["round"] == round_)), None)
    if not it:
        raise Refused(f"{cid} is not an approved Fix item waiting for build-code")
    s.side.put_in("fix_done", _key(it["round"], cid), {"sha": sha, "tests": tests or "passed"})
    return {"ok": True, "comment_id": cid, "sha": sha}


# --- final check ---------------------------------------------------------------------------------


def _git(s, *args):
    p = subprocess.run(["git", *args], cwd=s.worktree, capture_output=True, text=True, timeout=fixes.GIT_TIMEOUT)
    return p.returncode, (p.stdout if p.returncode == 0 else p.stderr)


def _kept_fixes(s):
    return [i for i in s.items if i.get("commit") and (s.decision(i) or {}).get("decision") == "fix"]


def _rejected_commits(s):
    return [i for i in s.items if i["pile"] == "fix" and i.get("commit")
            and (s.decision(i) or {}).get("decision") in REJECTED]


def _tests(s, it):
    done = (s.side.get("fix_done") or {}).get(_key(it["round"], it["comment_id"]))
    if done:
        return done.get("tests")
    for ev in it["evidence"]:
        if "tests passed" in ev:
            return "passed"
    return "not recorded"


def _replies(s):
    out = []
    for it in s.items:
        d = s.decision(it)
        if not d or d["decision"] in REJECTED:
            continue
        body = s.reply_body(it)
        if not body.strip():
            continue
        out.append({"comment_id": it["comment_id"], "round": it["round"], "author": it["author"],
                    "reply_url": (it.get("source") or {}).get("url"), "body": body,
                    "fix_commit": it.get("commit") if d["decision"] == "fix" else None,
                    "violations": s.check_reply(it)})
    return out


def compute_final(s):
    blockers = []
    if s.pending():
        blockers.append(f"{len(s.pending())} item(s) not answered yet")
    if not (s.side.get("dropped_ack") or {}).get(s.rounds_key):
        blockers.append("dropped list not reviewed (run dropped-done)")
    for it in s.approved_unfinished():
        blockers.append(f"{it['comment_id']}: approved Fix not applied yet (build-code, then fix-done)")
    replies = _replies(s)
    for r in replies:
        if r["violations"]:
            blockers.append(f"{r['comment_id']}: reply fails reply_check "
                            + ", ".join(v["rule"] for v in r["violations"]))
        if reply_check.promises_work(r["body"]) and not r["fix_commit"]:
            blockers.append(f"{r['comment_id']}: reply promises a change with no commit "
                            "(switch-to-fix, or reword with edit-reply)")
    for r in replies:
        if not r["reply_url"]:
            blockers.append(f"{r['comment_id']}: no comment url in collect.json (cannot build a reply task)")
    kept = _kept_fixes(s)
    diffs, note = [], None
    for it in kept:
        rc, out = _git(s, "show", "--format=%h %s", "--patch", it["commit"])
        diffs.append(out if rc == 0 else f"(commit {it['commit'][:10]} unavailable: {out.strip()})")
    return {"stage": "final", "rounds": s.rounds,
            "combined_diff": "\n".join(diffs) or "(no code changes)",
            "fix_commits": [{"comment_id": i["comment_id"], "sha": i["commit"]} for i in kept],
            "will_revert": [{"comment_id": i["comment_id"], "sha": i["commit"]} for i in _rejected_commits(s)],
            "tests": [{"comment_id": i["comment_id"], "result": _tests(s, i)} for i in kept],
            "replies": replies, "blockers": blockers, "ready": not blockers, "note": note}


def cmd_final(s):
    out = compute_final(s)
    out["display"] = display_final(out)
    s.side.put_in("final_shown", s.rounds_key, True)
    return out


# --- confirm ---------------------------------------------------------------------------------------


def _task_doc(s, tasks):
    branch = next((p["branch"] for p in reversed(s.packets) if p.get("branch")), None)
    return {"schema_version": "2", "producer": "pr-revise", "source": {"type": "session", "ref": None},
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "branching": dict({"strategy": "single"}, **({"branch": branch} if branch else {})),
            "tasks": tasks, "follow_ups": []}


def _pr_url(s):
    for it in s.items:
        u = ((it.get("source") or {}).get("url")) or ""
        if "/pull/" in u:
            return u.split("/pull/")[0] + f"/pull/{s.pr}"
    return f"https://github.com/{s.repo}/pull/{s.pr}"


def build_relay_tasks(s, replies):
    tasks, n = [], 0
    by_key = {(i["round"], i["comment_id"]): i for i in s.items}

    def nid():
        nonlocal n
        n += 1
        return f"T-{n:04d}"

    code_for = {}
    for it in _kept_fixes(s):
        tid = nid()
        code_for[(it["round"], it["comment_id"])] = tid
        tasks.append({"id": tid, "title": f"Review fix for {it['comment_id']}"[:80], "type": "AFK",
                      "description": f"Fix for reviewer comment {it['comment_id']}, committed during /pr-revise review.",
                      "acceptance_criteria": ["Tests pass with the fix applied"], "blocked_by": [],
                      "status": "done", "branch": None, "pr": _pr_url(s), "task_type": "code",
                      "commit": it["commit"]})
    for r in replies:
        it = by_key[(r["round"], r["comment_id"])]
        src = it.get("source") or {}
        t = {"id": nid(), "title": ("Reply: " + (it["comment"] or r["comment_id"]).strip().splitlines()[0])[:80]
             if (it["comment"] or "").strip() else f"Reply: {r['comment_id']}",
             "type": "AFK", "description": f"Post the approved reply to {r['reply_url']}",
             "acceptance_criteria": ["Reply posted to the reviewer's thread"],
             "blocked_by": [code_for[(r["round"], r["comment_id"])]]
             if (r["round"], r["comment_id"]) in code_for else [],
             "status": "not_started", "branch": None, "pr": None, "task_type": "reply",
             "reply_body": r["body"], "reply_url": r["reply_url"],
             "original_comment_body": it["comment"], "original_comment_author": it["author"]}
        if src.get("kind") == "inline" and src.get("thread_id"):
            t["thread_id"], t["thread_id_type"] = src["thread_id"], "graphql_node_id"
        else:
            t["thread_id"], t["thread_id_type"] = str(src.get("database_id") or ""), "database_id"
        if src.get("database_id") is not None:
            t["thread_database_id"] = str(src["database_id"])
        tasks.append(t)
    return tasks


def _write_json(path, doc):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
    os.replace(tmp, path)


def cmd_confirm(s):
    if not s.packets:
        done = (s.side.get("confirmed") or {})
        if done:
            return dict(list(done.values())[-1], already_confirmed=True)
        raise Refused("no finished unreviewed packet; nothing to confirm")
    if not (s.side.get("final_shown") or {}).get(s.rounds_key):
        raise Refused("run `final` and show it to the user before confirm")
    fin = compute_final(s)
    if fin["blockers"]:
        raise Refused("blocked: " + "; ".join(fin["blockers"]))
    # Declined or dropped Fix commits come back out before anything is pushed. Newest first.
    # Each completed revert is recorded, so a rerun after a mid-loop failure skips what is done.
    reverted = []
    done_reverts = s.side.get("reverted") or {}
    for it in reversed(_rejected_commits(s)):
        if it["commit"] in done_reverts:
            reverted.append(it["comment_id"])
            continue
        _valid_sha(it["commit"])
        rc, out = _git(s, "revert", "--no-edit", "--", it["commit"])
        if rc != 0:
            _git(s, "revert", "--abort")
            raise Refused(f"could not revert declined fix {it['commit'][:10]}: {out.strip()}")
        s.side.put_in("reverted", it["commit"], it["comment_id"])
        reverted.append(it["comment_id"])
    tasks = build_relay_tasks(s, fin["replies"])
    path = os.path.join(s.packets[-1]["run_dir"], "relay-tasks.json")
    _write_json(path, _task_doc(s, tasks))
    candidates = [{"comment_id": i["comment_id"], "author": i["author"], "claim": i["comment"],
                   "pr_url": _pr_url(s), "branch": next((p["branch"] for p in s.packets if p["round"] == i["round"]), None)}
                  for i in _kept_fixes(s) if i["facts"].get("code_confirms_comment") is True
                  and i["facts"].get("user_instruction") is not True]
    steps = [{"step": "gxpush", "command": os.path.expanduser("~/.dotfiles/.scripts/gxpush")}]
    if any(t["task_type"] == "reply" for t in tasks):
        steps.append({"step": "relay", "command": f"/relay {path}",
                      "note": "replies are pre-approved by the final check; relay still verifies each post"})
    out = {"ok": True, "reviewed_rounds": s.rounds, "task_file": path, "reverted": reverted,
           "handoff": steps, "attribution_candidates": candidates}
    done = dict(s.side.get("confirmed") or {})
    done[s.rounds_key] = out
    s.side.put("confirmed", done)
    # Mark reviewed before the hand-off runs: gxpush blocks while the packet is unreviewed.
    packet_status.mark_reviewed(s.repo, s.pr, rounds=set(s.rounds))
    return out


# --- repo assertion --------------------------------------------------------------------------------

_REMOTE_RE = re.compile(r"^(?:[a-z][a-z0-9+.-]*://(?:[^@/]+@)?[^/:]+(?::\d+)?/|[^@/\s]+@[^:/\s]+:)?/*(.+?)/*$", re.I)


def normalise_remote(url):
    """owner/repo (lowercase) from an https/ssh/scp-style git remote URL, or None."""
    m = _REMOTE_RE.match((url or "").strip())
    if not m:
        return None
    path = m.group(1)
    if path.lower().endswith(".git"):
        path = path[:-4]
    parts = path.split("/")
    if len(parts) < 2 or not all(parts[-2:]):
        return None
    return "/".join(parts[-2:]).lower()


def resolve_repo(cwd):
    """The Org/Repo of the worktree, in gh's own casing (packets are keyed by that spelling)."""
    try:
        p = subprocess.run([config.gh_bin(), "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
                           cwd=cwd, capture_output=True, text=True, timeout=config.GH_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as e:
        raise Refused(f"gh repo lookup failed: {e}")
    if p.returncode != 0 or not p.stdout.strip():
        raise Refused(f"gh repo lookup failed: {p.stderr.strip() or 'empty output'}")
    return p.stdout.strip()


def cmd_check_repo(s):
    """Compare the PR's base repo (gh) with the origin remote of the worktree. Refused on any
    lookup failure or mismatch."""
    try:
        p = subprocess.run([config.gh_bin(), "api", f"repos/{s.repo}/pulls/{s.pr}", "--jq", ".base.repo.full_name"],
                           capture_output=True, text=True, timeout=config.GH_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError) as e:
        raise Refused(f"gh lookup failed: {e}")
    if p.returncode != 0 or not p.stdout.strip():
        raise Refused(f"gh lookup failed: {p.stderr.strip() or 'empty output'}")
    gh_repo = p.stdout.strip().lower()
    try:
        g = subprocess.run(["git", "remote", "get-url", "origin"], cwd=s.worktree, capture_output=True,
                           text=True, timeout=fixes.GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        raise Refused(f"git remote lookup failed: {e}")
    if g.returncode != 0:
        raise Refused(f"git remote lookup failed: {g.stderr.strip() or 'no origin remote'}")
    git_repo = normalise_remote(g.stdout)
    if not git_repo:
        raise Refused(f"cannot parse git remote {g.stdout.strip()!r}")
    out = {"gh_repo": gh_repo, "git_remote_repo": git_repo, "match": gh_repo == git_repo}
    if not out["match"]:
        raise Refused(f"repo mismatch: PR base repo is {gh_repo}, origin remote is {git_repo}")
    return out


# --- CLI -------------------------------------------------------------------------------------------


_Parser = cli_kit.make_parser_class("review_session.py")


def _parser():
    ap = _Parser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", help="Org/Repo (default: looked up from the worktree)")
    ap.add_argument("--pr", required=True)
    ap.add_argument("--worktree", default=None, help="PR worktree for git (default cwd)")
    sub = ap.add_subparsers(dest="cmd", required=True, parser_class=_Parser)
    for name in ("status", "next", "dropped-done", "fix-tasks", "final", "confirm", "check-repo"):
        sub.add_parser(name)
    a = sub.add_parser("answer")
    a.add_argument("comment_id")
    a.add_argument("decision", choices=("keep", "drop", "fix", "decline"))
    a.add_argument("--reply")
    a.add_argument("--round", type=int)
    p = sub.add_parser("pullback")
    p.add_argument("comment_id")
    p.add_argument("--as", dest="as_", default="keep", choices=("keep", "fix"))
    p.add_argument("--round", type=int)
    w = sub.add_parser("switch-to-fix")
    w.add_argument("comment_id")
    w.add_argument("--round", type=int)
    e = sub.add_parser("edit-reply")
    e.add_argument("comment_id")
    e.add_argument("text")
    e.add_argument("--round", type=int)
    f = sub.add_parser("fix-done")
    f.add_argument("comment_id")
    f.add_argument("--sha", required=True)
    f.add_argument("--tests")
    f.add_argument("--round", type=int)
    return ap


def main(argv=None):
    config.refuse_in_worker("review_session.py")
    args = _parser().parse_args(argv)
    try:
        args.repo = args.repo or resolve_repo(args.worktree or os.getcwd())
        if args.cmd == "check-repo":  # needs no packet, so no Session
            s = argparse.Namespace(repo=args.repo, pr=str(args.pr), worktree=args.worktree or os.getcwd())
            print(json.dumps(cmd_check_repo(s), indent=2))
            return 0
        s = Session(args.repo, args.pr, args.worktree)
        c = args.cmd
        if c == "status":
            out = cmd_status(s)
        elif c == "next":
            out = cmd_next(s)
        elif c == "answer":
            out = cmd_answer(s, args.comment_id, args.decision, args.reply, args.round)
        elif c == "pullback":
            out = cmd_pullback(s, args.comment_id, args.as_, args.round)
        elif c == "switch-to-fix":
            out = cmd_switch_to_fix(s, args.comment_id, args.round)
        elif c == "edit-reply":
            out = cmd_edit_reply(s, args.comment_id, args.text, args.round)
        elif c == "dropped-done":
            out = cmd_dropped_done(s)
        elif c == "fix-tasks":
            out = cmd_fix_tasks(s)
        elif c == "fix-done":
            out = cmd_fix_done(s, args.comment_id, args.sha, args.tests, args.round)
        elif c == "final":
            out = cmd_final(s)
        else:
            out = cmd_confirm(s)
    except Refused as e:
        print(f"review_session.py: {e}", file=sys.stderr)
        return 1
    except (decision_log.DecisionLogError, decision_log.LearningWriteError, switch.StateError) as e:
        print(f"review_session.py: {e}", file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
