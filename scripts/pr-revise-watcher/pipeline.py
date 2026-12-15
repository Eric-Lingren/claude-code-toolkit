#!/usr/bin/env python3
"""pipeline.py - headless orchestrator for the pr-revise background steps (fixes are local commits only).

  pipeline.py run --repo Org/Repo --pr N [--worktree DIR] [--run-dir DIR]

Order: collect -> scope -> facts -> (dropped-but-needed check) -> actionability -> fact-check and
scope answers -> adversary -> rules -> reply drafts -> fixes (fixes.py, local commits, failed ones to Ask) -> packet assemble, validate, mark, register.
Every step is an existing script; this file only wires them and maps raw facts to rule facts
(build_record). The pile of every comment comes from rules.assign and nothing else, so a
background run never produces Fix for a comment the rules script did not route to Fix.

Failure policy: every step retries once on its own. A per-comment step that still fails sends
only that comment to Ask with its facts unknown ("couldn't verify"). A failed ticket lookup makes
ticket_present false and the reason is written into each affected record's evidence. A failed
scope or facts step degrades every comment to unknown facts (Ask). A failed collect ends the run
(nothing to review, nothing marked). A packet that fails validation is alerted and marks nothing.

Artifacts in the run dir (default <STATE_DIR>/runs/<repo>-<pr>-<ts>/):
  steps.jsonl  one row per step attempt: {ts, run_id, step, comment_id?, attempt, status, duration_s, error?}
  run.json     {run_id, repo, pr, round, status, steps: {name: {duration_s, attempts, failures}},
                failures: [...], piles, packet_path}   (the watcher reports it later via report.py)
  packet.json  the validated packet (contracts/pr-revise-packet-schema.json)

Test seams: run(..., steps={...}) replaces any entry of DEFAULT_STEPS; actionable(item) -> bool is
injectable (default poll.default_actionable, env PR_REVISE_ACTIONABLE).
Finish: a watcher-launched worker (PR_REVISE_WORKER=1) then asks for one watcher tick right away
(tick_kick.py), so the finish banner does not wait for the next interval.
Exit codes: 0 packet validated, 1 run failed or packet invalid, 2 bad arguments.
"""
import argparse
import hashlib
import json
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import adversary_step  # noqa: E402
import collect as collect_mod  # noqa: E402
import config  # noqa: E402
import decision_log  # noqa: E402
import facts as facts_mod  # noqa: E402
import fixes as fixes_mod  # noqa: E402
import fact_answers  # noqa: E402
import packet as packet_mod  # noqa: E402
import packet_status  # noqa: E402
import poll  # noqa: E402
import reply_drafts  # noqa: E402
import run_worktree  # noqa: E402
import rules  # noqa: E402
import scope_context  # noqa: E402
import tick_kick  # noqa: E402

UNKNOWN = "unknown"
ATTEMPTS = 2
# Per-comment steps (dropped check, fact-check, adversary, rules, draft) run on a small bounded
# pool; each comment is 4-5 headless claude calls. Env PR_REVISE_COMMENT_WORKERS overrides.
DEFAULT_COMMENT_WORKERS = 3


def comment_workers():
    try:
        return max(1, int(os.environ.get("PR_REVISE_COMMENT_WORKERS", DEFAULT_COMMENT_WORKERS)))
    except ValueError:
        return DEFAULT_COMMENT_WORKERS


def map_ordered(fn, seq, workers=None):
    """fn over seq on at most `workers` threads; results in the order of seq. Serial for 1 worker."""
    seq = list(seq)
    workers = min(workers or comment_workers(), len(seq)) or 1
    if workers <= 1:
        return [fn(x) for x in seq]
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="pr-revise-comment") as ex:
        return list(ex.map(fn, seq))
FACT_NAMES = ("code_confirms_comment", "fits_scope", "pr_did_not_drop_or_defer", "small_no_design_choice")
ANSWER_STEPS = {"code_confirms_comment": "fact_check_code", "fits_scope": "fact_check_scope",
                "pr_did_not_drop_or_defer": "fact_check_scope", "small_no_design_choice": "fact_check_scope"}


def _collect(repo, pr, hostname=None):
    return collect_mod.collect(repo, pr, hostname)


def _scope(repo, pr, worktree):
    return scope_context.build(repo, pr, worktree)


def _facts(collect_out, scope_out, user=None):
    return facts_mod.build_facts(collect_out, scope_out, facts_mod.resolve_user(user))


DEFAULT_STEPS = {
    "collect": _collect,
    "scope": _scope,
    "facts": _facts,
    "dropped_check": decision_log.mark_dropped_but_needed,
    "answer_item": fact_answers.answer_item,
    "scope_batch": fact_answers.scope_batch,
    "adversary": adversary_step.process,
    "assign": rules.assign,
    "draft": reply_drafts.run,
    "fixes": fixes_mod.step,
    "validate_and_mark": packet_mod.process,
}


class Recorder:
    """Per-step durations and failures: JSONL rows as they happen, a summary at the end."""

    def __init__(self, run_dir, run_id):
        self.run_dir, self.run_id = run_dir, run_id
        self.steps = {}
        self.failures = []
        self._lock = threading.Lock()  # steps/failures/steps.jsonl are shared by comment workers
        os.makedirs(run_dir, exist_ok=True)
        self.path = os.path.join(run_dir, "steps.jsonl")

    def row(self, step, attempt, status, duration, comment_id=None, error=None):
        r = {"ts": datetime.now(timezone.utc).isoformat(), "run_id": self.run_id, "step": step,
             "attempt": attempt, "status": status, "duration_s": round(duration, 4)}
        if comment_id is not None:
            r["comment_id"] = comment_id
        if error:
            r["error"] = error
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(r) + "\n")
            step_stats = self.steps.setdefault(step, {"duration_s": 0.0, "attempts": 0, "failures": 0})
            step_stats["duration_s"] = round(step_stats["duration_s"] + duration, 4)
            step_stats["attempts"] += 1
            if status != "ok":
                step_stats["failures"] += 1

    def failure(self, step, error, comment_id=None):
        failure = {"step": step, "error": error}
        if comment_id is not None:
            failure["comment_id"] = comment_id
        with self._lock:
            self.failures.append(failure)

    def attempt(self, step, fn, comment_id=None):
        """Run fn up to ATTEMPTS times. Return (value, None) or (None, last error text)."""
        err = "no attempt"
        for n in range(1, ATTEMPTS + 1):
            t0 = time.monotonic()
            try:
                value = fn()
            except Exception as e:  # noqa: BLE001 - a step may fail in any way
                err = f"{type(e).__name__}: {e}"
                self.row(step, n, "error", time.monotonic() - t0, comment_id, err)
                continue
            self.row(step, n, "ok", time.monotonic() - t0, comment_id)
            return value, None
        self.failure(step, err, comment_id)
        return None, err


def build_record(raw, item, scope, answers, actionable):
    """Map one comment's raw facts to the rule fact record. Pure, no I/O.

    raw: facts.py entry; answers: fact_answers facts object (or None); actionable: True/False/None
    (None = the check failed)."""
    ticket = (scope or {}).get("ticket") or {}
    is_user = raw.get("is_user")
    if actionable is False:
        user_instruction = False
    elif is_user is False:
        user_instruction = False
    elif is_user is True and actionable is True:
        user_instruction = True
    else:
        user_instruction = UNKNOWN
    rec = {
        "user_instruction": user_instruction,
        "praise_chatter_or_info_note": UNKNOWN if actionable is None else (actionable is False),
        "security_sensitive": UNKNOWN if raw.get("touches_blocked_path") is None else raw["touches_blocked_path"],
        "on_changed_line": UNKNOWN if raw.get("on_changed_line") is None else raw["on_changed_line"],
        "ticket_present": bool(ticket.get("found")),
    }
    for name in FACT_NAMES:
        a = ((answers or {}).get(name) or {}).get("answer", UNKNOWN)
        rec[name] = a if a is True or a is False else UNKNOWN
    return rec


def _evidence(record, assignment, answers, scope, extra):
    lines = list(extra)
    ticket = (scope or {}).get("ticket") or {}
    if not ticket.get("found"):
        lines.append(f"ticket lookup: {ticket.get('reason') or 'no ticket'}")
    for name, a in (answers or {}).items():
        for ev in a.get("evidence") or []:
            lines.append(f"{name}: \"{ev.get('quote')}\" ({ev.get('ref')})")
        if a.get("answer") == UNKNOWN and a.get("reason"):
            lines.append(f"{name}: unknown, {a['reason']}")
    lines.append(f"rule {assignment['rule_id']} (rules {assignment['rules_version']}) routed to {assignment['pile']}")
    return [x for x in lines if x and x.strip()]


def _fallback_assignment(err):
    try:
        version = rules.load_rules()["rules_version"]
    except Exception:  # noqa: BLE001
        version = "0.0.0"
    return {"pile": "ask", "rule_id": "pipeline-failure-ask", "rules_version": version,
            "user_instruction": False, "error": err}


def _unknown_answers(reason):
    return {n: {"answer": UNKNOWN, "evidence": [], "reason": f"{fact_answers.UNVERIFIED}: {reason}"}
            for n in FACT_NAMES}


def _empty_scope(reason):
    return {"title": "", "body": "", "head_ref": None, "changed_files": [],
            "ticket": {"found": False, "reason": reason}}


def run(repo, pr, worktree=None, run_dir=None, actionable=None, steps=None, alerts=None, mark=None,
        hostname=None, fix_options=None):
    st = dict(DEFAULT_STEPS, **(steps or {}))
    actionable = actionable or poll.default_actionable
    run_id = uuid.uuid4().hex[:12]
    run_dir = run_dir or os.path.join(
        config.RUNS_DIR, f"{repo.replace('/', '__')}-{pr}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{run_id[:4]}")
    rec = Recorder(run_dir, run_id)
    worktree = worktree or os.getcwd()
    # Every headless claude call of this run inherits the worker flag, worktree and the repo's
    # policy-account profile (config.claude_env), plus the guard hook wiring (config.claude_cmd).
    config.set_worker_context(repo=repo, worktree=worktree, allowed_dirs=[run_dir])
    summary = {"run_id": run_id, "repo": repo, "pr": pr, "round": None, "status": "failed",
               "started": datetime.now(timezone.utc).isoformat(), "packet_path": None, "errors": []}
    t_run = time.monotonic()

    def finish(status, errors=()):
        summary.update(status=status, errors=list(errors), steps=rec.steps, failures=rec.failures,
                       duration_s=round(time.monotonic() - t_run, 4),
                       finished=datetime.now(timezone.utc).isoformat())
        with open(os.path.join(run_dir, "run.json"), "w", encoding="utf-8") as fh:
            json.dump(summary, fh, indent=2)
        summary["run_json"] = os.path.join(run_dir, "run.json")
        return summary

    # 1. collect: no harvest, no run.
    collected, err = rec.attempt("collect", lambda: st["collect"](repo, pr, hostname))
    if err:
        return finish("failed", [f"collect failed: {err}"])
    summary["round"] = collected["round"]
    items = collected.get("items", [])
    # Keep the harvest next to the packet: the live review needs each comment's url and thread ids
    # to build reply tasks (review_session.py).
    with open(os.path.join(run_dir, "collect.json"), "w", encoding="utf-8") as fh:
        json.dump(collected, fh, indent=2)
    # The run dir is worker-writable; the hash goes into the watcher-owned packet index so the
    # review can tell a tampered collect.json from the harvest.
    with open(os.path.join(run_dir, "collect.json"), "rb") as fh:
        collect_sha = hashlib.sha256(fh.read()).hexdigest()

    # 2. scope: a failure becomes a missing ticket with the reason, so affected comments go to Ask.
    scope, err = rec.attempt("scope", lambda: st["scope"](repo, pr, worktree))
    scope_failed = err is not None
    if scope_failed:
        scope = _empty_scope(f"scope context unavailable: {err}")

    # 3. facts: model-free; a failure makes every raw fact unknown.
    facts_out, err = rec.attempt("facts", lambda: st["facts"](collected, scope))
    raw_by_id = {f["id"]: f for f in (facts_out or {}).get("facts", [])}
    facts_failed = err is not None

    # 4. dropped-but-needed, once per new comment. Never blocks the run.
    map_ordered(lambda it: rec.attempt("dropped_check", lambda: st["dropped_check"](
        repo, pr, it, it.get("thread_history")), it["id"]),
        [it for it in items if it.get("status") == "new"])

    # 4b. scope facts for every comment in one call (context sent once). Best effort: a comment
    # missing from the result falls back to its own per-comment scope call inside answer_item.
    batch_items = [it for it in items if (raw_by_id.get(it["id"]) or {}).get("is_user") is not True]
    scope_pre = {}
    if len(batch_items) > 1:
        try:
            scope_pre = st["scope_batch"](batch_items, scope) or {}
        except Exception:
            scope_pre = {}

    def process_comment(it):
        cid = it["id"]
        notes = []
        raw = raw_by_id.get(cid) or {"id": cid, "is_user": None, "touches_blocked_path": None,
                                     "on_changed_line": None}
        if facts_failed or cid not in raw_by_id:
            raw = {"id": cid, "is_user": None, "touches_blocked_path": None, "on_changed_line": None}
            notes.append("facts step unavailable: raw facts unknown")
        elif scope_failed:
            raw = dict(raw, on_changed_line=None)
        act, aerr = rec.attempt("actionability", lambda it=it: bool(actionable(it)), cid)
        if aerr:
            act = None
            notes.append(f"actionability check failed: {aerr}")
        base = build_record(raw, it, scope, None, act)

        # 5. fact-check and scope answers. Exempt: user instructions; skipped: praise/chatter.
        answers = None
        if base["user_instruction"] is True:
            notes.append("user instruction: fact-check and adversary skipped (exempt)")
        elif act is False:
            notes.append("praise or informational note: fact-check skipped")
        else:
            extra = {"scope_answers": scope_pre[cid]} if cid in scope_pre else {}
            answers, aerr = rec.attempt("fact_check", lambda it=it, x=extra: st["answer_item"](it, scope, **x)["facts"], cid)
            if aerr:
                answers = _unknown_answers(aerr)
                notes.append(f"couldn't verify: {aerr}")
            else:
                for name, a in answers.items():
                    if a.get("answer") == UNKNOWN and fact_answers.UNVERIFIED in str(a.get("reason", "")):
                        rec.failure(ANSWER_STEPS[name], a["reason"], cid)
        record = build_record(raw, it, scope, answers, act)

        # 6. adversary (fix/ignore candidates only) then rules. The assignment is the pile.
        if base["user_instruction"] is True or answers is None:
            assignment, aerr = rec.attempt("rules", lambda r=record: st["assign"](r, repo), cid)
            if aerr:
                assignment = _fallback_assignment(aerr)
                notes.append(f"rules failed: {aerr}")
        else:
            adv, aerr = rec.attempt("adversary", lambda it=it, r=record, a=answers: st["adversary"](
                dict(it, record=dict(r), facts=a), scope, repo), cid)
            if aerr:
                for n in adversary_step.attackable(answers):
                    record[n] = UNKNOWN
                notes.append(f"adversary failed: {aerr}")
                assignment, rerr = rec.attempt("rules", lambda r=record: st["assign"](r, repo), cid)
                if rerr:
                    assignment = _fallback_assignment(rerr)
            else:
                record = adv["record"]
                assignment = adv["assignment"]
                if adv.get("verdicts"):
                    notes.append("adversary verdicts: " + ", ".join(
                        f"{v['ref_id']}={v['verdict']}" for v in adv["verdicts"]))
        if it.get("trusted") is not True and assignment["pile"] == "fix":
            # Untrusted (or unstamped) commenter: stays visible, never auto-fixed. Fail closed.
            reason = it.get("untrusted_reason") or "untrusted commenter: no trust verdict"
            assignment = dict(assignment, pile="ask", rule_id="untrusted-commenter-ask")
            notes.append(reason)
        pile = assignment["pile"]
        for k in rules.fact_names():
            record.setdefault(k, UNKNOWN)
        evidence = _evidence(record, assignment, answers, scope, notes)
        return ({"comment_id": cid, "author": it.get("author") or "unknown", "comment": it.get("body") or "",
                 "pile": pile, "facts": {k: record[k] for k in rules.fact_names()}, "evidence": evidence,
                 "rule_id": assignment["rule_id"], "rules_version": assignment["rules_version"],
                 "draft_reply": ""},
                {"id": cid, "body": it.get("body"), "author": it.get("author"), "kind": it.get("kind"),
                 "pile": pile, "reason": "; ".join(evidence[-2:]), "fix_summary": None,
                 "out_of_scope": record.get("fits_scope") is False,
                 "disputed": record.get("code_confirms_comment") is False})

    # Comments are independent here (no worktree edits): bounded pool, results in comment order.
    processed = map_ordered(process_comment, items)
    records = [r for r, _ in processed]
    drafts_in = [d for _, d in processed]

    # 7. reply drafts: one call per comment so a failure only blanks that draft.
    by_id = {r["comment_id"]: r for r in records}
    def draft_one(c):
        out, derr = rec.attempt("drafts", lambda: st["draft"]([c], config.claude_bin())[0], c["id"])
        if derr or out.get("status") != "drafted":
            reason = derr or "; ".join(out.get("errors") or ["draft failed"])
            rec.failure("drafts", reason, c["id"])
            by_id[c["id"]]["evidence"].append(f"reply draft failed: {reason}")
        else:
            by_id[c["id"]]["draft_reply"] = out["reply_body"]

    map_ordered(draft_one, drafts_in)

    # 7b. fixes: one local commit per Fix item (step 6 of the orchestrator). Items it drops are
    # already Ask on their records, so the packet below stays valid. Never retried: a retry
    # could commit twice. A failure that stops the step moves every still-Fix record to Ask.
    ctx = dict(fix_options or {}, records=records, items=items, repo=repo, pr=pr, worktree=worktree,
               head_sha=(scope or {}).get("head_sha"), run_id=run_id)
    t0 = time.monotonic()
    try:
        fix_result = st["fixes"](ctx)
        rec.row("fixes", 1, "ok", time.monotonic() - t0)
    except Exception as e:  # noqa: BLE001 - fixes may fail in any way
        err = f"{type(e).__name__}: {e}"
        rec.row("fixes", 1, "error", time.monotonic() - t0, error=err)
        rec.failure("fixes", err)
        fix_result = {"status": "failed", "error": err}
        for r in records:
            if r["pile"] == "fix" and not any(
                    "fix committed locally" in ev for ev in r["evidence"]):
                fixes_mod.demote(r, f"fixes step failed ({err})")
    # 7c. a demoted Fix still carries a draft written as a Fix. Redraft it as an Ask through the same
    # drafter; if that fails the draft stays blank and stale (reply_check refuses it).
    for r in records:
        if not r.get("demoted_fix") or not r.get("draft_stale"):
            continue
        c = dict(next(d for d in drafts_in if d["id"] == r["comment_id"]), pile="ask", fix_summary=None,
                 reason="; ".join(r["evidence"][-2:]) + "; no edit was made, so do not say a change was or will be made")
        out, derr = rec.attempt("drafts", lambda c=c: st["draft"]([c], config.claude_bin())[0], c["id"])
        if derr or out.get("status") != "drafted":
            reason = derr or "; ".join(out.get("errors") or ["draft failed"])
            rec.failure("drafts", reason, c["id"])
            r["evidence"].append(f"reply redraft after demotion failed: {reason}")
        else:
            r["draft_reply"] = out["reply_body"]
            r["draft_stale"] = False
    summary["fixes"] = {k: v for k, v in (fix_result or {}).items() if k in (
        "status", "reason", "commits", "asked", "events", "fix_ref", "error")}

    # 8. assemble, validate, mark, register.
    packet = {"pr": f"{repo}#{pr}", "round": collected["round"], "review_state": "unreviewed",
              "records": records}
    packet_path = os.path.join(run_dir, "packet.json")
    with open(packet_path, "w", encoding="utf-8") as fh:
        json.dump(packet, fh, indent=2)
    kwargs = {}
    if alerts:
        kwargs["alerts"] = alerts
    if mark:
        kwargs["mark"] = mark
    t0 = time.monotonic()
    errors = st["validate_and_mark"](packet, collected, **kwargs)
    rec.row("packet", 1, "ok" if not errors else "error", time.monotonic() - t0,
            error=errors[0] if errors else None)
    summary["packet_path"] = packet_path
    summary["piles"] = {p: sum(1 for r in records if r["pile"] == p) for p in ("fix", "ask", "ignore")}
    if errors:
        rec.failure("packet", "; ".join(errors))
        return finish("failed", errors)
    # A failed scope step leaves head_ref empty; fall back to the PR head branch so the packet never
    # registers with branch None (gxpush looks packets up by branch).
    head_ref = (scope or {}).get("head_ref")
    if not head_ref:
        try:
            head_ref = run_worktree.head_branch(repo, pr)
        except Exception:
            head_ref = None
    # A run with no comments (a bare approval) leaves nothing to review, so it must not hold a ready
    # row or block gxpush.
    packet_status.register(repo, pr, head_ref, collected["round"],
                           review_state="unreviewed" if records else "reviewed",
                           collect_sha256=collect_sha)
    return finish("done")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--repo", required=True)
    r.add_argument("--pr", required=True, type=int)
    r.add_argument("--worktree")
    r.add_argument("--run-dir")
    r.add_argument("--hostname")
    args = ap.parse_args(argv)
    try:
        res = run(args.repo, args.pr, args.worktree, args.run_dir, hostname=args.hostname)
    finally:
        # A watcher-launched worker (flag set) asks for one tick right away, so the finish logic
        # and banner do not wait for the next interval. Success or failure; never fails the run.
        if os.environ.get(config.IDENTITY.worker_env_flag) == "1":
            tick_kick.spawn_after()
    print(json.dumps(res, indent=2))
    return 0 if res["status"] == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
