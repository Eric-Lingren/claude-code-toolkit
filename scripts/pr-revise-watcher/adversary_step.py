#!/usr/bin/env python3
"""adversary_step.py - the adversary step: try to refute fact answers, one judge rules, upheld => unknown.

What: for every comment whose provisional pile (rules.assign on the provisional fact record) is
fix or ignore, and that is not the user's own instruction, the pr-revise-adversary agent tries to
refute that comment's true/false fact answers with quoted evidence. One persona-judge call (comment
evidence pack mode, no panel) returns [{ref_id, verdict, reason}]. Each upheld refutation sets its
fact to "unknown"; rules.assign runs again so the comment lands in Ask. Ask items and user
instruction comments skip the adversary. The provisional pass ignores the repo switch, so the step
still runs while auto_fix is paused; the final assignment applies the switch as usual.
ref_id is "<comment id>:<fact name>".
Failure policy: an adversary step that cannot run unknowns every attackable fact of that comment; a
judge step that cannot run counts the refutations as upheld. Both send the comment to Ask.
Log: every skip, refutation, verdict and outcome is a JSON row in config.ADVERSARY_LOG.

Usage: adversary_step.py --collect collect.json --scope scope.json --records records.json [--repo Org/Repo]
  records.json: {"records": [{"id", "record": {fact: true|false|"unknown"}, "facts": {name: answer}}]}
  (facts is the fact_answers.py per-comment facts object).
Prints {"results": [{id, skipped, provisional, refutations, verdicts, record, assignment}]}.
Claude binary and timeout: env PR_REVISE_CLAUDE_BIN, PR_REVISE_CLAUDE_TIMEOUT_S (see fact_answers.py).
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402
import evidence_pack  # noqa: E402
import fact_answers  # noqa: E402
import rules  # noqa: E402

ADVERSARY_AGENT = "pr-revise-adversary"
JUDGE_AGENT = "persona-judge"
UNKNOWN = "unknown"
VERDICTS = ("upheld", "rejected")


def _log(row):
    row = dict(row, ts=datetime.now(timezone.utc).isoformat())
    os.makedirs(os.path.dirname(config.ADVERSARY_LOG), exist_ok=True)
    with open(config.ADVERSARY_LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def attackable(facts):
    """Fact names with a true/false answer: the ones a refutation can overturn."""
    return [n for n, a in (facts or {}).items() if isinstance(a, dict) and a.get("answer") in (True, False)]


def ref_id(cid, fact):
    return f"{cid}:{fact}"


def adversary_call(cid, pack, facts, names):
    req = {"evidence_pack": pack, "fact_answers": {n: facts[n] for n in names}}

    def attempt():
        out = fact_answers.call_claude(ADVERSARY_AGENT, req)
        got = out.get("refutations")
        if not isinstance(got, list):
            raise fact_answers.StepError("adversary output has no refutations list")
        res, seen = [], set()
        for r in got:
            if not isinstance(r, dict) or r.get("fact") not in names or r["fact"] in seen:
                continue  # not an attackable fact, or a repeat: dropped
            if not str(r.get("quote") or "").strip() or not str(r.get("problem") or "").strip():
                continue  # a refutation without a quote or a problem is not evidence
            seen.add(r["fact"])
            res.append({"ref_id": ref_id(cid, r["fact"]), "fact": r["fact"], "problem": r["problem"],
                        "quote": r["quote"], "ref": r.get("ref", "")})
        return res
    return fact_answers.run_step(attempt)


def judge_call(cid, pack, refs):
    req = {"mode": "comment_evidence_pack", "evidence_pack": pack,
           "refutations": [{"ref_id": r["ref_id"], "claim": r["fact"], "problem": r["problem"],
                            "quote": r["quote"], "ref": r["ref"]} for r in refs]}
    want = sorted(r["ref_id"] for r in refs)

    def attempt():
        out = fact_answers.call_claude(JUDGE_AGENT, req, allow_list=True)
        if not isinstance(out, list) or any(not isinstance(v, dict) or "error" in v for v in out):
            raise fact_answers.StepError("judge returned an error or non-array")
        if sorted(str(v.get("ref_id")) for v in out) != want or any(v.get("verdict") not in VERDICTS for v in out):
            raise fact_answers.StepError("judge verdicts must be one upheld|rejected per ref_id")
        return [{"ref_id": v["ref_id"], "verdict": v["verdict"], "reason": v.get("reason", "")} for v in out]
    return fact_answers.run_step(attempt)


def _provisional(record):
    rec = {k: v for k, v in record.items() if k != "repo"}
    return rules.assign(rec)  # repo=None: the switch is not applied, so a paused auto_fix still runs us


def process(item, scope, repo=None):
    cid = item["id"]
    record = dict(item.get("record") or {})
    facts = item.get("facts") or {}
    out = {"id": cid, "skipped": None, "provisional": None, "refutations": [], "verdicts": [], "record": record}
    prov = _provisional(record)
    out["provisional"] = prov
    if prov["user_instruction"]:
        out["skipped"] = "user-instruction"
    elif prov["pile"] not in ("fix", "ignore"):
        out["skipped"] = "provisional-ask"
    if out["skipped"]:
        _log({"event": "skipped", "id": cid, "reason": out["skipped"], "provisional_pile": prov["pile"]})
        out["assignment"] = rules.assign(record, repo=repo)
        return out

    pack = evidence_pack.build(item, scope)
    names = attackable(facts)
    unknown_facts = set()
    refs, err = adversary_call(cid, pack, facts, names) if names else ([], None)
    if err:
        _log({"event": "adversary_failed", "id": cid, "error": err})
        unknown_facts.update(names)
    out["refutations"] = refs or []
    for r in out["refutations"]:
        _log(dict(r, event="refutation", id=cid))
    if out["refutations"]:
        verdicts, err = judge_call(cid, pack, out["refutations"])
        if err:
            _log({"event": "judge_failed", "id": cid, "error": err})
            verdicts = [{"ref_id": r["ref_id"], "verdict": "upheld", "reason": f"judge failed: {err}"}
                        for r in out["refutations"]]
        out["verdicts"] = verdicts
        fact_of = {r["ref_id"]: r["fact"] for r in out["refutations"]}
        for verdict in verdicts:
            _log(dict(verdict, event="verdict", id=cid))
            if verdict["verdict"] == "upheld":
                unknown_facts.add(fact_of[verdict["ref_id"]])
    for fact in sorted(unknown_facts):
        record[fact] = UNKNOWN
    out["assignment"] = rules.assign(record, repo=repo)
    _log({"event": "outcome", "id": cid, "unknown_facts": sorted(unknown_facts),
          "provisional_pile": prov["pile"], "pile": out["assignment"]["pile"],
          "rule_id": out["assignment"]["rule_id"]})
    return out


def run_all(items, scope, repo=None):
    return [process(i, scope, repo) for i in items]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--collect", required=True)
    ap.add_argument("--scope", required=True)
    ap.add_argument("--records", required=True)
    ap.add_argument("--repo")
    args = ap.parse_args(argv)
    loaded = []
    for path in (args.collect, args.scope, args.records):
        with open(path, encoding="utf-8") as fh:
            loaded.append(json.load(fh))
    collect, scope, recs = loaded
    by_id = {r["id"]: r for r in recs.get("records", [])}
    items = [dict(i, record=by_id[i["id"]].get("record", {}), facts=by_id[i["id"]].get("facts", {}))
             for i in collect.get("items", []) if i.get("id") in by_id]
    print(json.dumps({"results": run_all(items, scope, args.repo)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
