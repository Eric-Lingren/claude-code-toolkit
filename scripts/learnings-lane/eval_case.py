#!/usr/bin/env python3
"""eval_case.py: the test case /improve-skill-learnings proposes beside a diff for a skill that has an eval.json.

What: when the interactive run applies a learning to a skill with a real benchmark definition, a headless claude call
  drafts one scenario plus assertions for that learning's situation. This module owns everything around that call:
  eligible        the eval.json path for a target, or None. Needs 10 or more usable corrections (eval_eligibility) and a skill
                  config.scorable accepts (an eval.json with config.MIN_SCORABLE_SCENARIOS or more scenarios). Below the line
                  no test case is drafted and no benchmark runs; eval_backfill.py builds the cases once the skill crosses it. The one-scenario stubs run-tasks,
                  run-task-followups and tasks-to-linear are never eligible and are never written to.
  build_prompt    test_case_prompt.md filled with the learnings, the diff and the names already in the file.
  parse_draft     the drafter's raw answer to a case dict, or an error string. The case must pass check_case: a scenario
                  with name/prompt/context and a correction_kind (the script adds source_id, the first applied learning,
                  and held_out, the side, fixed when the case is added), 1 to MAX_ASSERTIONS pass/fail assertions each
                  with scope, correction_kind, correction_ids (applied learning ids) and optionally a `check` (regex or
                  json_schema; never `command`, a drafted file would run a program; no `check` means the judges vote
                  pass or fail; no rubric), names new and snake_case. The whole merged document must then pass
                  eval_checks.validate_eval against the existing one (a test case is only added or retired, never
                  edited), the logic behind `eval_checks.py validate`. A draft that fails is dropped: the proposal goes
                  on without a test case and says why.
  merged_text     the eval.json text with the case added (json indent 2, which every real eval.json round-trips through).
  write_atomic    tmp file plus os.replace, the only writer, called at apply only.
Tests: scripts/tests/test_lane_interactive_run_test_case.py (no model is called).
"""
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", HERE / "config.py")
validator_stage = load_module("validator_stage", HERE / "validator_stage.py")
BENCH_SKILL = HERE.parent.parent / "skills" / "improve-skill-benchmarks"
eval_checks = load_module("eval_checks", BENCH_SKILL / "scripts" / "eval_checks.py")
eval_eligibility = load_module("eval_eligibility", HERE / "eval_eligibility.py")

PROMPT = HERE / "test_case_prompt.md"
FORMAT_DOC = BENCH_SKILL / "resources" / "eval-json-example.md"
NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
MAX_ASSERTIONS = 3
MAX_DIFF_CHARS = 6000
MAX_SHOWN_CASE_ERRORS = 3
HELD_OUT_SHARE = config.HELD_OUT_SHARE  # about 40% of test cases are held out; the side is fixed when a case is added and never moves


def eval_path(target, shared_root=None):
    """skills/improve-skill-benchmarks/runs/<target>/eval.json under the shared root: the file a case for target goes in."""
    root = Path(shared_root) if shared_root else validator_stage.shared_root()
    return root / "skills" / "improve-skill-benchmarks" / "runs" / target / "eval.json"


def eligible(target, shared_root=None, rows=None, prior=None):
    """The eval.json path when target has config.EVAL_ELIGIBLE_MIN_CORRECTIONS or more usable corrections (one way: a skill
    in the eligibility state file stays eligible) and a real benchmark definition (config.scorable), else None. Below the
    line a learning is still applied, but no test case is drafted and no benchmark step runs.
    rows: learnings rows (default: the learnings file); prior: skills already recorded eligible (default: the state file)."""
    root = Path(shared_root) if shared_root else validator_stage.shared_root()
    if rows is None:
        try:
            rows = eval_eligibility.load_rows(config.UNIFIED)
        except OSError:
            rows = []
    if prior is None:
        prior = eval_eligibility.load_state(Path(config.state_dir()) / config.EVAL_ELIGIBILITY_FILE)
    if target not in eval_eligibility.compute_eligible(rows, prior):
        return None
    return eval_path(target, root) if config.scorable(target, root) else None


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


# --- the draft -----------------------------------------------------------------------------------------------------

def defang(text, tag):
    """text with any closing `tag` marker broken, so untrusted text cannot close the data block it sits in."""
    return re.sub(rf"</\s*{tag}\s*>", lambda match: match.group(0).replace("</", "<\\/"), text, flags=re.I)


def build_prompt(skill, path, rows, diff, doc, format_doc=None):
    """Prompt for the drafter. rows: the applied learning rows; doc: the parsed existing eval.json.
    The learnings and the diff are untrusted (session transcripts, PR comments): the template frames them as data and
    defang keeps them from closing their tags. format_doc: the path the drafter reads for the check formats."""
    learnings = "\n".join(
        f"- {row['id']}: problem: {row.get('problem')} | lesson: {row.get('lesson')} | fix: {row.get('fix')}" for row in rows)
    learnings = defang(learnings, "learnings")
    clipped = diff if len(diff) <= MAX_DIFF_CHARS else diff[:MAX_DIFF_CHARS] + "\n[diff cut]"
    clipped = defang(clipped, "diff")
    names = lambda key: ", ".join(item.get("name", "?") for item in doc.get(key) or [] if isinstance(item, dict)) or "(none)"
    return validator_stage.fill(PROMPT.read_text(), {
        "skill": skill, "eval_path": path, "format_doc": format_doc or FORMAT_DOC, "learnings": learnings, "diff": clipped,
        "scenario_names": names("scenarios"), "assertion_names": names("assertions")})


def check_case(case, doc, known_ids=None):
    """Errors (strings) for a drafted case dict against the existing eval doc; [] when usable.
    A case is a scenario (the test case input, carrying source_id, correction_kind, held_out) plus 1 to MAX_ASSERTIONS
    pass/fail assertions (each with scope, correction_kind and correction_ids; see eval_checks.assertion_format_errors).
    known_ids: when given, the source id and every correction id must be one of them (the learnings being applied)."""
    if not isinstance(case, dict) or set(case) - {"scenario", "assertions"}:
        return ["answer must be an object with scenario and assertions only"]
    errors = []
    scenario = case.get("scenario")
    if not isinstance(scenario, dict):
        return ["scenario must be an object"]
    taken_scenarios = {existing.get("name") for existing in doc.get("scenarios") or [] if isinstance(existing, dict)}
    taken = {existing.get("name") for existing in doc.get("assertions") or [] if isinstance(existing, dict)}
    errors += eval_checks.scenario_format_errors(scenario, "scenario")
    if scenario.get("retired"):
        errors.append("scenario.retired must be absent or false on a new test case")
    if known_ids is not None and isinstance(scenario.get("source_id"), str) and scenario["source_id"] not in known_ids:
        errors.append(f"scenario.source_id {scenario['source_id']!r} is not one of the applied learnings")
    for key in ("name", "prompt"):
        if not isinstance(scenario.get(key), str) or not scenario[key].strip():
            errors.append(f"scenario.{key} must be a non-empty string")
    if not isinstance(scenario.get("context"), str):
        errors.append("scenario.context must be a string (empty when the skill needs no extra input)")
    name = scenario.get("name")
    if isinstance(name, str) and (not NAME_RE.fullmatch(name) or name in taken_scenarios):
        errors.append(f"scenario.name {name!r} must be new snake_case")
    assertions = case.get("assertions")
    if not isinstance(assertions, list) or not 1 <= len(assertions) <= MAX_ASSERTIONS:
        return errors + [f"assertions must be an array of 1 to {MAX_ASSERTIONS}"]
    for index, assertion in enumerate(assertions):
        label = f"assertions[{index}]"
        if not isinstance(assertion, dict):
            errors.append(f"{label} must be an object")
            continue
        errors += eval_checks.assertion_format_errors(assertion, label, {name} if isinstance(name, str) else set())
        if known_ids is not None and isinstance(assertion.get("correction_ids"), list):
            errors += [f"{label}.correction_ids {one!r} is not one of the applied learnings"
                       for one in assertion["correction_ids"] if isinstance(one, str) and one not in known_ids]
        aname = assertion.get("name")
        if not isinstance(aname, str) or not NAME_RE.fullmatch(aname) or aname in taken:
            errors.append(f"{label}.name {aname!r} must be new snake_case")
        else:
            taken.add(aname)
        if not isinstance(assertion.get("description"), str) or not assertion["description"].strip():
            errors.append(f"{label}.description must be a non-empty string")
        if "weight" in assertion and (isinstance(assertion["weight"], bool) or not isinstance(assertion["weight"], (int, float)) or assertion["weight"] <= 0):
            errors.append(f"{label}.weight must be a number above 0")
        if "hard_gate" in assertion and not isinstance(assertion["hard_gate"], bool):
            errors.append(f"{label}.hard_gate must be true or false")
        if isinstance(assertion.get("check"), dict) and assertion["check"].get("kind") == "command":
            errors.append(f"{label}.check.kind command is not drafted")
    return errors


def merged_doc(doc, case):
    out = dict(doc)
    out["scenarios"] = list(doc.get("scenarios") or []) + [case["scenario"]]
    out["assertions"] = list(doc.get("assertions") or []) + list(case["assertions"])
    return out


def dump(doc):
    return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"


def held_out_side(source_id, scenario_name, doc=None, kind=None):
    """True when a new test case lands on the held-out side. Made once when the case is added and written into the case,
    so the side never moves. With doc (the eval.json so far) and kind: balanced within the kind, the held-out count of the
    kind (this case included) is round(HELD_OUT_SHARE * cases of the kind), so the case is held out only while the kind is
    short of that count. Without them: a stable pseudo-random pick from a hash of the ids."""
    if doc is not None and kind is not None:
        same = [s for s in doc.get("scenarios") or [] if isinstance(s, dict) and s.get("correction_kind") == kind]
        held = sum(1 for s in same if s.get("held_out") is True)
        return held < int(HELD_OUT_SHARE * (len(same) + 1) + 0.5)
    digest_bits = hashlib.sha256(f"{source_id}:{scenario_name}".encode()).digest()
    return int.from_bytes(digest_bits[:4], "big") / 2 ** 32 < HELD_OUT_SHARE


def stamp_scenario(scenario, rows, doc=None):
    """The drafted scenario with the fields the script owns: source_id (the first applied learning) and the held-out
    side. The drafter does not choose either. Unchanged when there are no rows or the scenario is not an object."""
    if not rows or not isinstance(scenario, dict):
        return scenario
    source_id = rows[0]["id"]
    side = held_out_side(source_id, scenario.get("name"), doc, scenario.get("correction_kind"))
    return {**scenario, "source_id": source_id, "held_out": side}


def parse_draft(raw, doc, rows=None):
    """(case, None) for a usable draft; (None, reason) when the answer is unusable or says no case can be written.
    rows: the applied learning rows; when given the scenario gets its source_id and held-out side from them, and every
    correction id must be one of theirs. Validation = check_case plus eval_checks.validate_eval over the merged
    document with the existing one as `previous` (an existing test case is never edited)."""
    parsed = validator_stage.parse_json(raw) if isinstance(raw, str) else (raw if isinstance(raw, dict) else {})
    if not isinstance(parsed, dict) or not parsed:
        return None, "the drafter's answer was not a JSON object"
    if parsed.get("scenario") is None:
        return None, "the drafter wrote no test case: " + str(parsed.get("reason") or "no reason given")
    case = {"scenario": stamp_scenario(parsed.get("scenario"), rows, doc), "assertions": parsed.get("assertions"), **{
        key: value for key, value in parsed.items() if key not in ("scenario", "assertions", "reason")}}
    errors = check_case(case, doc, {row["id"] for row in rows} if rows else None)
    if not errors:
        errors = eval_checks.validate_eval(merged_doc(doc, case), previous=doc)
    if errors:
        return None, "the drafted test case failed validation: " + "; ".join(errors[:MAX_SHOWN_CASE_ERRORS])
    return case, None


def draft_raw(prompt, cwd=None):
    """One headless claude call, restricted like every lane call (Read, Grep, Glob; dontAsk; timeout), run in cwd."""
    return validator_stage.call_claude(prompt, config.TEST_CASE_MODEL, cwd=cwd)


def draft_sandboxed(target, path, rows, diff, doc):
    """Draft in an empty temp cwd holding only copies of the eval.json and the format doc, which the prompt points at.
    The untrusted learnings and diff then cannot steer the drafter's Read/Grep/Glob at anything else in the checkout."""
    with tempfile.TemporaryDirectory(prefix="eval-case-") as tmp:
        staged_eval = Path(tmp) / "eval.json"
        staged_format = Path(tmp) / FORMAT_DOC.name
        shutil.copyfile(path, staged_eval)
        shutil.copyfile(FORMAT_DOC, staged_format)
        return draft_raw(build_prompt(target, staged_eval, rows, diff, doc, staged_format), cwd=tmp)


def propose_case(target, rows, diff, call=None, shared_root=None, repo=None):
    """The test case block for a proposal, or None when the target has no eval.json (nothing is said about it).
    {"skill", "eval_path", "base": sha256 of the file now, "scenario", "assertions", "new_text"} when a case was drafted
    and passed validation; {"skill", "eval_path", "dropped": reason} when the call failed or the draft did not validate."""
    path = eligible(target, shared_root)
    if path is None:
        return None
    block = {"skill": target, "eval_path": str(path.resolve())}
    if repo is not None and not path.resolve().is_relative_to(Path(repo).resolve()):
        return {**block, "dropped": "no test case drafted: the eval.json is outside the repo being changed"}
    try:
        text = path.read_text()
        doc = json.loads(text)
        if not isinstance(doc, dict):
            raise ValueError("eval.json is not an object")
        raw = (call(build_prompt(target, path, rows, diff, doc)) if call
               else draft_sandboxed(target, path, rows, diff, doc))
    except (OSError, ValueError, RuntimeError) as exc:  # RuntimeError: ClaudeCallError, a failed or timed out call
        return {**block, "dropped": f"no test case drafted: {exc}"}
    case, reason = parse_draft(raw, doc, rows)
    if case is None:
        return {**block, "dropped": reason}
    return {**block, "base": digest(text), "scenario": case["scenario"], "assertions": case["assertions"],
            "new_text": dump(merged_doc(doc, case))}


def revalidate(block):
    """Errors for a proposal's test case block as it would be written; [] when it still validates. Apply runs this.
    Re-runs check_case on the block's scenario and assertions against the base document (the file on disk, which apply
    has just checked against the block's digest), so an edited proposal.json gets the same field checks as a draft, and
    requires new_text to be that base plus exactly that case."""
    try:
        doc = json.loads(block["new_text"])
    except ValueError as exc:
        return [f"new_text is not JSON: {exc}"]
    try:
        base = json.loads(Path(block["eval_path"]).read_text())
    except (OSError, ValueError, KeyError) as exc:
        return [f"base eval.json unreadable: {exc}"]
    if not isinstance(base, dict):
        return ["base eval.json is not an object"]
    case = {"scenario": block.get("scenario"), "assertions": block.get("assertions")}
    errors = check_case(case, base)
    if errors:
        return errors
    if doc != merged_doc(base, case):
        return ["new_text is not the base eval.json plus the proposed scenario and assertions"]
    return eval_checks.validate_eval(doc, previous=base)


def write_atomic(path, text):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
