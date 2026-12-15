#!/usr/bin/env python3
"""Fact answers: per-comment fact-check and scope steps with quoted evidence, run headless.

What: for each PR comment, runs two agent steps through `claude -p` and prints
  {"answers": [{"id", "facts": {name: {"answer": true|false|"unknown", "evidence": [{quote, ref}],
   "reason"?}}}]}
for the rules fact names code_confirms_comment (investigator-code agent, a Sonnet leaf, repo search),
fits_scope, pr_did_not_drop_or_defer and small_no_design_choice (pr-revise-scope agent).
Contract: contracts/pr-revise-fact-answer-schema.json. A true or false answer needs quoted
evidence; scope quotes must appear verbatim in the supplied comment, ticket or PR text. Each step
retries once (two attempts). A step that still fails, or breaks the contract, yields "unknown" with
reason "couldn't verify" for that comment only; other comments are unaffected.
Usage: fact_answers.py --collect collect.json --scope scope.json [--repo-dir DIR]
Claude binary: env PR_REVISE_CLAUDE_BIN (default config.CLAUDE_BIN_DEFAULT); tests point it at a stub.
Batching: scope_batch answers the three scope facts for many comments in one call so the ticket, PR
text and changed files are sent once; a malformed reply or entry falls back to the per-comment scope_step.
Per-call timeout: env PR_REVISE_CLAUDE_TIMEOUT_S (default 300).
"""
import argparse
import json
import os
import re
import subprocess
import sys

import jsonschema

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402
SCHEMA_PATH = os.path.join(HERE, "..", "..", "contracts", "pr-revise-fact-answer-schema.json")

CODE_AGENT = "investigator-code"
SCOPE_AGENT = "pr-revise-scope"
CODE_FACT = "code_confirms_comment"
SCOPE_FACTS = ["fits_scope", "pr_did_not_drop_or_defer", "small_no_design_choice"]
ATTEMPTS = 2
CLAUDE_TIMEOUT_S = 300
UNVERIFIED = "couldn't verify"
VERDICT_MAP = {"VERIFIED_TRUE": True, "VERIFIED_FALSE": False}


class StepError(Exception):
    """One attempt of a step failed (call, parse or contract)."""


def _schema():
    with open(SCHEMA_PATH, encoding="utf-8") as fh:
        return json.load(fh)


def validate_answer(answer):
    """Contract errors for one fact answer (empty list when valid)."""
    v = jsonschema.Draft7Validator(_schema())
    return [e.message for e in v.iter_errors(answer)]


def claude_bin():
    return config.claude_bin()


def call_claude(agent, request, cwd=None, allow_list=False):
    """Run `claude -p --agent AGENT` with the request on stdin; return the parsed JSON object
    (or array when allow_list, for agents like persona-judge that reply with an array)."""
    prompt = "Answer the request below with the single JSON object your instructions define.\nINPUT:\n" \
        + json.dumps(request)
    timeout = float(os.environ.get("PR_REVISE_CLAUDE_TIMEOUT_S", CLAUDE_TIMEOUT_S))
    try:
        p = subprocess.run(config.claude_cmd("-p", "--agent", agent, "--output-format", "json"),
                           input=prompt, capture_output=True, text=True, cwd=cwd, timeout=timeout,
                           env=config.claude_env())
    except (OSError, subprocess.TimeoutExpired) as e:
        raise StepError(f"{agent} call failed: {e}")
    if p.returncode:
        raise StepError(f"{agent} exited {p.returncode}: {(p.stderr or p.stdout).strip()[-200:]}")
    return parse_output(p.stdout, allow_list)


def parse_output(text, allow_list=False):
    """claude --output-format json wraps the reply in {"result": "<text>"}; the text is the agent JSON."""
    try:
        obj = json.loads(text)
    except ValueError:
        raise StepError("output is not JSON")
    if isinstance(obj, dict) and isinstance(obj.get("result"), str):
        inner = obj["result"].strip()
        m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", inner, re.S)
        try:
            obj = json.loads(m.group(1) if m else inner)
        except ValueError:
            raise StepError("agent reply is not JSON")
    if not isinstance(obj, dict) and not (allow_list and isinstance(obj, list)):
        raise StepError("agent reply is not a JSON object")
    return obj


def run_step(attempt):
    """Run attempt() up to ATTEMPTS times; return (result, None) or (None, last error text)."""
    err = "no attempt"
    for _ in range(ATTEMPTS):
        try:
            return attempt(), None
        except StepError as e:
            err = str(e)
    return None, err


def _norm(s):
    return " ".join(s.split()).lower()


def _unknown(reason):
    return {"answer": "unknown", "evidence": [], "reason": f"{UNVERIFIED}: {reason}"}


def _clean(fact, answer):
    """Validated answer minus the fact key, or raise StepError."""
    full = {"fact": fact, "answer": answer.get("answer"), "evidence": answer.get("evidence", [])}
    errs = validate_answer(full)
    if errs:
        raise StepError(f"{fact} breaks contract: {errs[0]}")
    return {"answer": full["answer"], "evidence": full["evidence"]}


def code_step(item, cwd):
    claim = f"The review comment is true of the code. Comment on {item.get('path')}:{item.get('line')}: {item['body']}"
    req = {"sub_claim": claim, "cwd": cwd or os.getcwd(), "comment": {"id": item["id"]}}

    def attempt():
        out = call_claude(CODE_AGENT, req, cwd)
        verdict = out.get("verdict")
        if verdict not in ("VERIFIED_TRUE", "VERIFIED_FALSE", "INSUFFICIENT_EVIDENCE", "CONTESTED"):
            raise StepError("investigator output has no valid verdict")
        evidence = [{"quote": e.get("quote", ""), "ref": e.get("ref", "")}
                    for e in (out.get("evidence") or []) if isinstance(e, dict)][:3]
        return _clean(CODE_FACT, {"answer": VERDICT_MAP.get(verdict, "unknown"), "evidence": evidence})
    return run_step(attempt)


def scope_step(item, scope):
    req = dict(_scope_context(scope), comment={"id": item["id"], "body": item["body"],
                                                "path": item.get("path"), "line": item.get("line")})
    corpus_parts = _scope_corpus(scope)

    def attempt():
        out = call_claude(SCOPE_AGENT, req)
        return _check_scope_answers(out.get("answers"), item["body"], corpus_parts)
    return run_step(attempt)


def _scope_context(scope):
    ticket = scope.get("ticket") or {}
    return {"ticket": ticket if ticket.get("found") else None, "pr_title": scope.get("title"),
            "pr_body": scope.get("body"), "changed_files": [f.get("path") for f in scope.get("changed_files", [])]}


def _scope_corpus(scope):
    ticket = scope.get("ticket") or {}
    return [scope.get("body") or "", (ticket.get("title") or "") + "\n" + (ticket.get("body") or "")]


def _check_scope_answers(answers, body, corpus_parts):
    """Validated {fact: {answer, evidence}} for one comment's three scope answers, or raise StepError."""
    if not isinstance(answers, list):
        raise StepError("scope output has no answers list")
    by = {a.get("fact"): a for a in answers if isinstance(a, dict)}
    if sorted(by) != sorted(SCOPE_FACTS) or len(answers) != len(SCOPE_FACTS):
        raise StepError("scope output must answer exactly the three scope facts")
    corpus = _norm(" ".join([body] + corpus_parts))
    res = {}
    for fact in SCOPE_FACTS:
        res[fact] = _clean(fact, by[fact])
        for ev in res[fact]["evidence"]:
            if _norm(ev["quote"]) not in corpus:
                raise StepError(f"{fact} quote not found in supplied text")
    return res


def scope_batch(items, scope):
    """One pr-revise-scope call for all items: {comment id: {fact: answer}} for every entry that
    validates. A failed call, a malformed reply or a bad entry just leaves that id out, so the caller
    falls back to the per-comment scope_step for it. Single attempt: the fallback is the retry."""
    items = [i for i in items if i.get("id") is not None]
    if not items:
        return {}
    req = dict(_scope_context(scope), comments=[
        {"id": i["id"], "body": i["body"], "path": i.get("path"), "line": i.get("line")} for i in items])
    try:
        out = call_claude(SCOPE_AGENT, req)
    except StepError:
        return {}
    results = out.get("results")
    if not isinstance(results, list):
        return {}
    bodies = {i["id"]: i["body"] for i in items}
    corpus_parts = _scope_corpus(scope)
    done = {}
    for r in results:
        if not isinstance(r, dict) or r.get("id") not in bodies or r["id"] in done:
            continue
        try:
            done[r["id"]] = _check_scope_answers(r.get("answers"), bodies[r["id"]], corpus_parts)
        except StepError:
            continue
    return done


def answer_item(item, scope, code_check=True, cwd=None, scope_answers=None):
    """All four fact answers for one comment; a failed step only unknowns its own facts.
    scope_answers: already-validated scope facts from scope_batch; skips the per-comment scope call."""
    facts = {}
    if code_check:
        res, err = code_step(item, cwd)
        facts[CODE_FACT] = res if res else _unknown(err)
    res, err = (scope_answers, None) if scope_answers else scope_step(item, scope)
    for fact in SCOPE_FACTS:
        facts[fact] = res[fact] if res else _unknown(err)
    return {"id": item["id"], "facts": facts}


def answer_all(items, scope, cwd=None):
    out = []
    try:
        batch = scope_batch(items, scope) if len(items) > 1 else {}
    except Exception:  # batching is an optimisation; per-comment calls still run
        batch = {}
    for item in items:
        try:
            out.append(answer_item(item, scope, cwd=cwd, scope_answers=batch.get(item.get("id"))))
        except Exception as e:  # one comment never sinks the rest
            facts = {n: _unknown(str(e)) for n in [CODE_FACT] + SCOPE_FACTS}
            out.append({"id": item.get("id"), "facts": facts})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--collect", required=True)
    ap.add_argument("--scope", required=True)
    ap.add_argument("--repo-dir", default=None)
    args = ap.parse_args(argv)
    with open(args.collect, encoding="utf-8") as fh:
        collect = json.load(fh)
    with open(args.scope, encoding="utf-8") as fh:
        scope = json.load(fh)
    print(json.dumps({"answers": answer_all(collect.get("items", []), scope, args.repo_dir)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
