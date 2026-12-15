#!/usr/bin/env python3
"""Rerun Claude's fact questions on stored benchmark cases, scored with and without the judge step.

What: for each stored case (local store, needs the comment text; the committed snapshot cannot do
  this) re-asks the fact questions through fact_answers, then assigns a pile twice: WITHOUT the
  adversary/judge step (rules.assign on the fresh facts) and WITH it (adversary_step.process).
  Each pile is graded against the user's label (benchmark.expected_pile) by the deterministic
  improve-agent-benchmarks grader (agent-eval grade.py check(), contracts/pr-revise-sorting-contract.json).
  Reports both scores plus the ask rate. The ask rate is reported only, never a gate: exit is always 0.
  Calls models: NOT part of run-all-tests.sh. Env PR_REVISE_CLAUDE_BIN points at a stub in tests.
Stored facts stay for the non-model facts (ticket_present, security_sensitive, on_changed_line,
  user_instruction); the scope facts are re-answered from the comment text alone (the store holds no
  ticket or PR text). code_confirms_comment is re-answered only with --code-check --repo-dir DIR.
Usage: benchmark_rerun.py [--store FILE] [--limit N] [--code-check --repo-dir DIR] [--if-changed] [--since CASE_ID]
  Each case's row is appended to config.STATE_DIR/rerun-rows.jsonl as it completes; --since CASE_ID
  resumes after an interrupted run, reusing those saved rows.
  --if-changed: run only when the fact-question fingerprint (pr-revise agents + fact_answers.py)
  differs from the last run's, recorded in config.STATE_DIR/rerun-state.json.
"""
import argparse
import glob
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "agent-eval"))
import adversary_step  # noqa: E402
import benchmark  # noqa: E402
import config  # noqa: E402
import fact_answers  # noqa: E402
import grade  # noqa: E402
import rules  # noqa: E402

SHARED = os.path.join(HERE, "..", "..")
CONTRACT = os.path.join(SHARED, "contracts", "pr-revise-sorting-contract.json")


def fingerprint():
    files = sorted(glob.glob(os.path.join(SHARED, "agents", "pr-revise", "*.md"))) + [
        os.path.join(HERE, "fact_answers.py")]
    h = hashlib.sha256()
    for f in files:
        with open(f, "rb") as fh:
            h.update(os.path.basename(f).encode() + fh.read())
    return h.hexdigest()


def _state_path():
    return os.path.join(config.STATE_DIR, "rerun-state.json")


def _record(case, answers, code_check):
    rec = dict(case.get("facts") or {})
    for name, a in answers.items():
        if name != fact_answers.CODE_FACT or code_check:
            rec[name] = a["answer"]
    return rec


def score(rows, which):
    """grade.py scoring of one variant ('without' / 'with'): {pass, fail, score}."""
    with open(CONTRACT, encoding="utf-8") as fh:
        check = json.load(fh)["checks"][0]
    pass_count = fail_count = 0
    for r in rows:
        rec = {"final_output": json.dumps({"pile": r[which]}), "expected": {"pile": r["label"]}}
        res, _ = grade.check(check, rec)
        pass_count += bool(res)
        fail_count += res is False
    return {
        "pass": pass_count,
        "fail": fail_count,
        "score": round(pass_count / (pass_count + fail_count), 4) if pass_count + fail_count else None,
    }


def _rows_path():
    return os.path.join(config.STATE_DIR, "rerun-rows.jsonl")


def load_rows(path):
    """Rows already appended by an interrupted run (a torn last line is dropped)."""
    rows = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    break
    except OSError:
        pass
    return rows


def rerun(store_cases, code_check=False, cwd=None, rows_path=None):
    """Rerun each case; with rows_path each row is appended (JSONL) the moment its case completes."""
    scope = {"title": "", "body": "", "ticket": {}, "changed_files": []}
    rows = []
    for c in store_cases:
        item = {"id": c["comment_id"], "body": c.get("comment") or "", "path": None, "line": None}
        ans = fact_answers.answer_item(item, scope, code_check=code_check, cwd=cwd)["facts"]
        rec = _record(c, ans, code_check)
        without = rules.assign(rec)["pile"]
        judged = adversary_step.process(dict(item, record=rec, facts=ans), scope)
        rows.append({"case_id": benchmark.case_id(c), "label": benchmark.expected_pile(c),
                     "stored": c.get("claude_pile"), "without": without, "with": judged["assignment"]["pile"]})
        if rows_path:
            with open(rows_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rows[-1]) + "\n")
    return rows


def report(rows):
    return {"cases": len(rows), "without_judge": score(rows, "without"), "with_judge": score(rows, "with"),
            "ask_rate": {"stored": benchmark.ask_rate(rows, "stored"),
                         "without_judge": benchmark.ask_rate(rows, "without"),
                         "with_judge": benchmark.ask_rate(rows, "with")},
            "gate": None, "rows": rows}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--store")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--code-check", action="store_true")
    ap.add_argument("--repo-dir")
    ap.add_argument("--if-changed", action="store_true")
    ap.add_argument("--since", metavar="CASE_ID",
                    help="resume an interrupted run: skip cases up to and including CASE_ID and keep the "
                         "rows already saved in config.STATE_DIR/rerun-rows.jsonl")
    args = ap.parse_args(argv)
    fp = fingerprint()
    if args.if_changed:
        try:
            with open(_state_path()) as fh:
                if json.load(fh).get("fingerprint") == fp:
                    print(json.dumps({"skipped": "fact questions unchanged"}))
                    return 0
        except (OSError, ValueError):
            pass
    cs = [c for c in benchmark.cases(args.store) if c.get("comment")]
    if args.limit:
        cs = cs[:args.limit]
    os.makedirs(config.STATE_DIR, exist_ok=True)
    prior = []
    if args.since:
        ids = [benchmark.case_id(c) for c in cs]
        if args.since not in ids:
            ap.error("--since %s matches no case" % args.since)
        cs = cs[ids.index(args.since) + 1:]
        prior = load_rows(_rows_path())
    else:
        open(_rows_path(), "w").close()
    rows = prior + rerun(cs, args.code_check, args.repo_dir, _rows_path())
    print(json.dumps(report(rows)))
    with open(_state_path(), "w") as fh:
        json.dump({"fingerprint": fp}, fh)
    return 0


if __name__ == "__main__":
    sys.exit(main())
