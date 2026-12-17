#!/usr/bin/env python3
"""eval_checks.py: scripted scoring for eval.json assertions that carry a `check` field.

What: an assertion may carry an optional `check` object. An assertion with a `check` is scored by this script
  (100 on pass, 0 on fail, no judge call). An assertion without one goes to the 3-judge panel as before.
  Check kinds (exact field names; unknown fields are rejected by validate_eval):
    {"kind": "regex", "pattern": "<python re>", "flags": "ims" (optional), "expect": "match"|"no_match" (default "match")}
        re.search over the whole output. Pass when the result agrees with `expect`.
    {"kind": "json_schema", "schema": {<JSON Schema, draft-07 keywords>}}
        The output must parse as JSON (the whole text, else the first fenced ```json block) and validate against the schema.
    {"kind": "run_record", "source": "branch"|"commands"|"denied", "pattern": "<python re>", "flags": "ims" (optional),
     "expect": "match"|"no_match" (default "match")}
    {"kind": "run_record", "source": "service_calls", "service": "gh", "command": "pr view" (optional prefix),
     "args": ["--json"] (optional, each must appear in the call), "expect": "match"|"no_match" (default "match")}
        Decided from the run record (<run_dir>/cases/<id>.run.json, written by worktree_run.py), not the model output, so
        process assertions (wrong branch, a blocked command, a stub call that never fired) are scripted. branch: the branch
        name searched by the pattern. commands: the pattern is searched over the commands run, one per line (use flags "m"
        for ^ / $). denied: the same over the target of each denied action. service_calls: "match" passes when a stub call
        matching service/command/args was recorded, "no_match" when none was. No run record = fail.
    {"kind": "command", "argv": ["prog", "arg", ...], "timeout_seconds": <number, default 10, max 60>}
        argv is run directly (no shell). The output arrives on stdin and as a file whose path is in $EVAL_OUTPUT_FILE.
        Exit status 0 = pass, nonzero = fail. A timeout, a missing program or a launch error = fail.
        argv[0] that contains "/" and is relative resolves against the directory of the eval.json.
        Runs in a fresh empty temp directory with an env of only PATH, LANG, HOME (that temp dir) and EVAL_OUTPUT_FILE.
        This is a restricted env and cwd, not a sandbox: the command can still reach anything the user can.
  Trust: eval.json is trusted input, like the skill under test. A command check runs whatever eval.json names.
  The model output is never interpolated into argv or a shell string; it reaches the command only through stdin and the file.
  stdout and stderr are captured and truncated to MAX_CAPTURE chars each; the process group is killed on timeout.
Test case format (resources/eval-json-example.md): a scenario carries source_id (learning or mistake-group id),
  correction_kind, held_out (the side, fixed when added, never moved) and an optional retired flag. An assertion carries
  scope (general: runs on every test case; test_case: runs on its `scenario` only), correction_kind and correction_ids
  (at least one), and is pass/fail only: no rubric. Test cases are only added or retired, never edited (validate_eval
  `previous`). A scenario or assertion with none of the new fields is legacy and still validates until its eval is rebuilt.
Evidence: every scripted verdict is a cell in the same shape as a judge cell (scenario, assertion, score, judge_scores,
  reason) plus scored_by "check", check_kind and evidence (what the script saw: the match, the schema errors, exit status
  and captured output). reason is the evidence for a failing cell and null for a passing one, as judges do for 0 and 25.
  judge_scores is [] for a scripted cell: no judge ran.
CLI:
  eval_checks.py validate <eval.json> [--previous <old eval.json>]  exit 1 and one error per line when invalid
      --previous also refuses an edit or removal of a test case the old file held (only adding or retiring is allowed)
  eval_checks.py score --eval <eval.json> --scenario <name> --output-file <path|->
      prints {"scripted": [cells], "judged": [assertion names still needing the panel]}
Tests: scripts/tests/test_eval_checks_scripted.py. No test calls a model.
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

CHECK_KINDS = ("regex", "json_schema", "command", "run_record")
RUN_RECORD_TEXT_SOURCES = ("branch", "commands", "denied")  # decided by a regex over the record text
RUN_RECORD_SOURCES = RUN_RECORD_TEXT_SOURCES + ("service_calls",)
DEFAULT_TIMEOUT = 10
MAX_TIMEOUT = 60
MAX_CAPTURE = 2000
MAX_UTF8_BYTES_PER_CHAR = 4
CAPTURE_BYTE_SLACK = 4  # extra bytes so a cut mid-character still decodes the final char
MATCH_EVIDENCE_CHARS = 200
KILL_GRACE = 1.0  # seconds to wait for output after killing a timed-out check
REGEX_TIMEOUT = 5
MAX_SHOWN_ERRORS = 5  # schema violations listed before "(+N more)"
REGEX_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}
TIERS = (0, 25, 50, 75, 100)
# Inclusive upper bound of the raw judge score that snaps to each TIERS entry.
SNAP_UPPER = (12, 37, 62, 87, 100)
FAIL_TIER_MAX_SCORE = TIERS[1]
FENCED_JSON = re.compile(r"```json\s*\n(.*?)```", re.DOTALL)
_KEYS = {
    "regex": {"kind", "pattern", "flags", "expect"},
    "json_schema": {"kind", "schema"},
    "command": {"kind", "argv", "timeout_seconds"},
    "run_record": {"kind", "source", "pattern", "flags", "expect", "service", "command", "args"},
}
# The test case format. A scenario is the test case input; the case-level metadata lives on it. An assertion is
# pass/fail only (a `check` scores it by script, otherwise 3 judges vote pass or fail on its description).
KIND_RE = re.compile(r"^[a-z][a-z0-9_]*$")
SCOPES = ("general", "test_case")
SCENARIO_NEW_KEYS = {"source_id", "correction_kind", "held_out", "retired"}
# guards_against: the mistake a case is there to catch, for humans; it is never sent to the simulator or the judges.
SCENARIO_KEYS = {"name", "prompt", "context", "guards_against"} | SCENARIO_NEW_KEYS
ASSERTION_NEW_KEYS = {"scope", "scenario", "correction_kind", "correction_ids"}
ASSERTION_KEYS = {"name", "description", "check", "weight", "hard_gate"} | ASSERTION_NEW_KEYS


# --- validation ----------------------------------------------------------------------------------------------------

def _schema_validator():
    try:
        import jsonschema
    except ImportError:
        return None
    return jsonschema.Draft7Validator


def _non_local_refs(node):
    """Every `$ref` value in a schema that is not a local `#...` pointer (would make jsonschema fetch it)."""
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and not (isinstance(value, str) and value.startswith("#")):
                found.append(value)
            else:
                found.extend(_non_local_refs(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_non_local_refs(item))
    return found


def _has_nested_quantifier(pattern):
    """True when an unbounded-or-multi repeat contains another unbounded-or-multi repeat (ReDoS shape)."""
    try:
        import re._parser as parser  # py3.11+
    except ImportError:  # pragma: no cover
        import sre_parse as parser
    repeats = (parser.MAX_REPEAT, parser.MIN_REPEAT)

    def multi(node):
        return node[0] in repeats and node[1][1] > 1

    def contains_multi(items):
        for op, arg in items:
            if multi((op, arg)) or any(contains_multi(sub) for sub in _children(op, arg)):
                return True
        return False

    def _children(op, arg):
        if op in repeats:
            return [arg[2]]
        if op == parser.SUBPATTERN:
            return [arg[3]]
        if op == parser.BRANCH:
            return list(arg[1])
        return []

    def walk(items):
        for op, arg in items:
            if multi((op, arg)) and contains_multi(arg[2]):
                return True
            if any(walk(sub) for sub in _children(op, arg)):
                return True
        return False

    try:
        return walk(parser.parse(pattern))
    except Exception:
        return False


def _schema_patterns(node):
    """Every regex a schema hands to jsonschema: `pattern` values and `patternProperties` keys."""
    found = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "pattern" and isinstance(value, str):
                found.append(value)
            elif key == "patternProperties" and isinstance(value, dict):
                found.extend(pattern_key for pattern_key in value if isinstance(pattern_key, str))
                found.extend(_schema_patterns(list(value.values())))
            else:
                found.extend(_schema_patterns(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_schema_patterns(item))
    return found


def _nested_quantifier_schema_patterns(schema):
    return [schema_pattern for schema_pattern in _schema_patterns(schema) if _has_nested_quantifier(schema_pattern)]


def validate_check(check):
    """Errors (strings) for one `check` object; [] when well formed."""
    if not isinstance(check, dict):
        return ["check must be an object"]
    kind = check.get("kind")
    if kind not in CHECK_KINDS:
        return [f"check.kind must be one of {', '.join(CHECK_KINDS)}, got {kind!r}"]
    errors = [f"check has unknown field {unknown_key!r} for kind {kind}" for unknown_key in sorted(set(check) - _KEYS[kind])]
    if kind == "regex":
        pattern = check.get("pattern")
        flags = check.get("flags", "")
        if not isinstance(pattern, str) or not pattern:
            errors.append("check.pattern must be a non-empty string")
        elif isinstance(flags, str) and set(flags) <= set(REGEX_FLAGS):
            try:
                re.compile(pattern, _flag_bits(flags))
            except re.error as exc:
                errors.append(f"check.pattern does not compile: {exc}")
            else:
                if _has_nested_quantifier(pattern):
                    errors.append("check.pattern has a nested quantifier (a repeat inside a repeat), which can backtrack "
                                  "catastrophically; rewrite it without one")
        if not isinstance(flags, str) or not set(flags) <= set(REGEX_FLAGS):
            errors.append("check.flags must be a string made of i, m, s")
        if check.get("expect", "match") not in ("match", "no_match"):
            errors.append("check.expect must be 'match' or 'no_match'")
    elif kind == "json_schema":
        schema = check.get("schema")
        if not isinstance(schema, (dict, bool)):
            errors.append("check.schema must be a JSON Schema object")
        elif _non_local_refs(schema):
            errors.append("check.schema has a non-local $ref; only local '#/...' pointers are allowed")
        elif _nested_quantifier_schema_patterns(schema):
            errors.append("check.schema has a pattern/patternProperties regex with a nested quantifier (a repeat inside "
                          "a repeat), which can backtrack catastrophically; rewrite it without one")
        else:
            validator = _schema_validator()
            if validator is not None:
                try:
                    validator.check_schema(schema)
                except Exception as exc:  # jsonschema.SchemaError
                    errors.append(f"check.schema is not a valid JSON Schema: {str(exc).splitlines()[0]}")
    elif kind == "run_record":
        errors += _run_record_errors(check)
    else:
        argv = check.get("argv")
        if not (isinstance(argv, list) and argv and all(isinstance(argument, str) and argument for argument in argv)):
            errors.append("check.argv must be a non-empty array of non-empty strings")
        timeout = check.get("timeout_seconds", DEFAULT_TIMEOUT)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= MAX_TIMEOUT:
            errors.append(f"check.timeout_seconds must be a number above 0 and at most {MAX_TIMEOUT}")
    return errors


def _run_record_errors(check):
    errors = []
    source = check.get("source")
    if source not in RUN_RECORD_SOURCES:
        return [f"check.source must be one of {', '.join(RUN_RECORD_SOURCES)}, got {source!r}"]
    if check.get("expect", "match") not in ("match", "no_match"):
        errors.append("check.expect must be 'match' or 'no_match'")
    if source in RUN_RECORD_TEXT_SOURCES:
        for key in ("service", "command", "args"):
            if key in check:
                errors.append(f"check.{key} is only for source service_calls")
        regex_check = {"kind": "regex", "pattern": check.get("pattern"), "flags": check.get("flags", "")}
        errors += [e for e in validate_check(regex_check)]
    else:
        for key in ("pattern", "flags"):
            if key in check:
                errors.append(f"check.{key} is only for sources {', '.join(RUN_RECORD_TEXT_SOURCES)}")
        if not isinstance(check.get("service"), str) or not check.get("service"):
            errors.append("check.service must be a non-empty string")
        if "command" in check and (not isinstance(check["command"], str) or not check["command"].strip()):
            errors.append("check.command must be a non-empty string")
        args = check.get("args", [])
        if not (isinstance(args, list) and all(isinstance(a, str) and a for a in args)):
            errors.append("check.args must be an array of non-empty strings")
    return errors


def scenario_format_errors(scenario, label):
    """Errors for the new-format fields of one scenario (a test case input): source id, correction kind, held-out side,
    retired flag, and unknown keys. `label` prefixes each message, e.g. "scenario" or "scenarios[0]"."""
    errors = [f"{label} has unknown field {key!r}" for key in sorted(set(scenario) - SCENARIO_KEYS)]
    if not isinstance(scenario.get("source_id"), str) or not scenario["source_id"].strip():
        errors.append(f"{label}.source_id must be a non-empty string")
    if not isinstance(scenario.get("correction_kind"), str) or not KIND_RE.fullmatch(scenario["correction_kind"]):
        errors.append(f"{label}.correction_kind must be a snake_case name")
    if not isinstance(scenario.get("held_out"), bool):
        errors.append(f"{label}.held_out must be true or false")
    if "retired" in scenario and not isinstance(scenario["retired"], bool):
        errors.append(f"{label}.retired must be true or false")
    return errors


def assertion_format_errors(assertion, label, scenario_names=None):
    """Errors for the new-format fields of one assertion: scope, the scenario a test case assertion is bound to,
    correction kind, correction ids, no rubric (pass/fail only), and unknown keys. scenario_names: the scenario names a
    test case assertion may bind to; None skips that lookup."""
    errors = [f"{label} has unknown field {key!r}" for key in sorted(set(assertion) - ASSERTION_KEYS)]
    if "rubric" in assertion:
        errors.append(f"{label} has a rubric: assertions are pass/fail only; drop it (without a check the judges "
                      "vote pass or fail on the description)")
    scope, bound = assertion.get("scope"), assertion.get("scenario")
    if scope not in SCOPES:
        errors.append(f"{label}.scope must be one of {', '.join(SCOPES)}")
    elif scope == "general" and "scenario" in assertion:
        errors.append(f"{label} has scope general, which runs on every test case, so it names no scenario")
    elif scope == "test_case":
        if not isinstance(bound, str) or not bound:
            errors.append(f"{label}.scenario must name the test case the assertion belongs to")
        elif scenario_names is not None and bound not in scenario_names:
            errors.append(f"{label}.scenario {bound!r} names no scenario of this test case or file")
    if not isinstance(assertion.get("correction_kind"), str) or not KIND_RE.fullmatch(assertion["correction_kind"]):
        errors.append(f"{label}.correction_kind must be a snake_case name")
    ids = assertion.get("correction_ids")
    if not isinstance(ids, list) or not ids:
        errors.append(f"{label}.correction_ids must list at least one correction id")
    else:
        if not all(isinstance(one, str) and one.strip() for one in ids):
            errors.append(f"{label}.correction_ids must be non-empty strings")
        elif len(set(ids)) != len(ids):
            errors.append(f"{label}.correction_ids has a duplicate id")
    return errors


def _is_new_scenario(scenario):
    return bool(set(scenario) & SCENARIO_NEW_KEYS)


def _is_new_assertion(assertion):
    return bool(set(assertion) & ASSERTION_NEW_KEYS)


def _by_name(items):
    return {item["name"]: item for item in items if isinstance(item, dict) and isinstance(item.get("name"), str)}


def immutability_errors(obj, previous):
    """Errors when `obj` changes a test case that `previous` already held. Test cases are only added or retired: a
    scenario or assertion of `previous` must come back unchanged, except that a scenario may gain `retired: true`.
    A scenario or assertion that is new must use the new format, and a scenario cannot be added already retired."""
    errors = []
    for kind, key in (("scenario", "scenarios"), ("assertion", "assertions")):
        old, new = _by_name(previous.get(key) or []), _by_name(obj.get(key) or [])
        for name, was in old.items():
            now = new.get(name)
            if now is None:
                errors.append(f"{kind} {name} was removed: test cases are never removed, retire the case instead")
            elif now != was and not (kind == "scenario" and not was.get("retired") and now == {**was, "retired": True}):
                errors.append(f"{kind} {name} was changed: test cases are never edited, add a new one "
                              "(a case may only gain retired: true)")
        for name, now in new.items():
            if name in old:
                continue
            if kind == "scenario" and now.get("retired"):
                errors.append(f"scenario {name} was added already retired")
            if not (_is_new_scenario(now) if kind == "scenario" else _is_new_assertion(now)):
                errors.append(f"{kind} {name} is new, so it must use the new test case format")
    return errors


def validate_eval(obj, previous=None):
    """Errors for the parts of an eval.json this script owns: assertion names, every `check`, and the new test case
    format. A scenario or assertion that carries any new-format field must carry them all (a legacy one with none is
    still accepted). previous: the eval.json as it was before this change; when given, a test case it held may not be
    edited or removed, only retired, and every new one must use the new format."""
    if not isinstance(obj, dict):
        return ["eval.json must be an object"]
    errors = []
    assertions = obj.get("assertions")
    if not isinstance(assertions, list):
        return ["assertions must be an array"]
    scenarios = obj.get("scenarios", [])
    if not isinstance(scenarios, list):
        return ["scenarios must be an array"]
    seen_scenarios = set()
    for index, scenario in enumerate(scenarios):
        label = f"scenarios[{index}]"
        if not isinstance(scenario, dict):
            errors.append(f"{label} must be an object")
            continue
        name = scenario.get("name")
        if isinstance(name, str) and name:
            if name in seen_scenarios:
                errors.append(f"{label}.name {name!r} is duplicated")
            seen_scenarios.add(name)
        if _is_new_scenario(scenario):
            errors += scenario_format_errors(scenario, label)
    seen = set()
    for index, assertion in enumerate(assertions):
        label = f"assertions[{index}]"
        if not isinstance(assertion, dict):
            errors.append(f"{label} must be an object")
            continue
        name = assertion.get("name")
        if not isinstance(name, str) or not name:
            errors.append(f"{label}.name must be a non-empty string")
        elif name in seen:
            errors.append(f"{label}.name {name!r} is duplicated")
        else:
            seen.add(name)
            label = f"assertion {name}"
        if _is_new_assertion(assertion):
            errors += assertion_format_errors(assertion, label, seen_scenarios)
        if "check" in assertion:
            errors += [f"{label}: {error}" for error in validate_check(assertion["check"])]
    if isinstance(previous, dict):
        errors += immutability_errors(obj, previous)
    return errors


# --- the three check kinds -----------------------------------------------------------------------------------------

def _flag_bits(flags):
    bits = 0
    for flag in flags or "":
        bits |= REGEX_FLAGS[flag]
    return bits


def _clip(text):
    text = text or ""
    return text if len(text) <= MAX_CAPTURE else text[:MAX_CAPTURE] + "...[truncated]"


def _verdict(passed, kind, evidence):
    return {"passed": passed, "score": 100 if passed else 0, "kind": kind, "evidence": evidence}


_REGEX_CHILD = (
    "import json, re, sys\n"
    "checks, out = json.load(sys.stdin)\n"
    "for p, f in checks:\n"
    "    m = re.search(p, out, f)\n"
    "    print(json.dumps(None if m is None else [m.group(0)[:%d], m.start()]), flush=True)\n" % MAX_CAPTURE
)


def _reap(proc):
    """Wait briefly for a killed child; never block on a grandchild that kept the pipes open."""
    try:
        proc.communicate(timeout=KILL_GRACE)
    except subprocess.TimeoutExpired:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream:
                try:
                    stream.close()
                except OSError:
                    pass


def _read_capped(path):
    """Read at most MAX_CAPTURE+1 chars worth of bytes from a capture file."""
    with open(path, "rb") as fh:
        return fh.read(MAX_CAPTURE * MAX_UTF8_BYTES_PER_CHAR + CAPTURE_BYTE_SLACK)


def _search_regex_batch(specs, output):
    """re.search for each (pattern, bits) in specs against one output, in ONE killable subprocess (one timeout
    budget for the batch). Returns one (found, timed_out, exit_code) per spec, as _search_regex does. The child
    prints one line per spec as it finishes, so after a kill or crash the finished specs keep their results,
    the stuck/crashed spec is blamed, and the specs after it are re-run in a fresh child."""
    if not specs:
        return []
    payload = json.dumps([[list(spec) for spec in specs], output])
    proc = subprocess.Popen([sys.executable, "-I", "-c", _REGEX_CHILD], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    timed_out = False
    try:
        out, _ = proc.communicate(payload.encode("utf-8"), timeout=REGEX_TIMEOUT)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            out, _ = proc.communicate(timeout=KILL_GRACE)
        except subprocess.TimeoutExpired:
            _reap(proc)
            out = b""
    results = []
    for line in (out or b"").decode("utf-8", "replace").splitlines():
        try:
            hit = json.loads(line)
        except ValueError:
            break
        results.append((tuple(hit) if hit else None, False, None))
        if len(results) == len(specs):
            break
    if len(results) < len(specs):
        if timed_out:
            results.append((None, True, None))
        else:
            results.append((None, False, proc.returncode or 1))
        rest = specs[len(results):]
        if rest:
            results += _search_regex_batch(rest, output)
    return results


def _search_regex(pattern, bits, output):
    """re.search in a killable subprocess. Returns (found, timed_out, exit_code); found is None or (text, start); exit_code is the child's nonzero exit status, else None."""
    return _search_regex_batch([(pattern, bits)], output)[0]


class _Found:
    def __init__(self, text, start):
        self._text, self._start = text, start

    def group(self, _n=0):
        return self._text

    def start(self):
        return self._start


def _run_regex(check, output):
    return _regex_verdict(check, _search_regex(check["pattern"], _flag_bits(check.get("flags", "")), output))


def run_regex_checks(checks, output):
    """Verdicts for several validated regex checks against one output, sharing one child process."""
    hits = _search_regex_batch([(check["pattern"], _flag_bits(check.get("flags", ""))) for check in checks], output)
    return [_regex_verdict(check, hit) for check, hit in zip(checks, hits)]


def _regex_verdict(check, search_result):
    hit, timed_out, exit_code = search_result
    if timed_out:
        return _verdict(False, "regex", f"pattern {check['pattern']!r} timed out after {REGEX_TIMEOUT}s (catastrophic backtracking?)")
    if exit_code is not None:
        return _verdict(False, "regex", f"pattern {check['pattern']!r} could not be evaluated: regex child exited with status {exit_code}")
    found = _Found(*hit) if hit else None
    expect = check.get("expect", "match")
    if expect == "match":
        if found:
            return _verdict(True, "regex", f"pattern {check['pattern']!r} matched {_clip(found.group(0))[:MATCH_EVIDENCE_CHARS]!r} at {found.start()}")
        return _verdict(False, "regex", f"pattern {check['pattern']!r} found no match in the output")
    if found:
        return _verdict(False, "regex", f"forbidden pattern {check['pattern']!r} matched {_clip(found.group(0))[:MATCH_EVIDENCE_CHARS]!r} at {found.start()}")
    return _verdict(True, "regex", f"forbidden pattern {check['pattern']!r} not found")


def _parse_json(output):
    try:
        return json.loads(output), None
    except ValueError as whole:
        fenced = FENCED_JSON.search(output)
        if fenced:
            try:
                return json.loads(fenced.group(1)), None
            except ValueError as exc:
                return None, f"fenced json block is not valid JSON: {exc}"
        return None, f"output is not valid JSON: {whole}"


_SCHEMA_CHILD = (
    "import json,sys\n"
    "from jsonschema import Draft7Validator\n"
    "schema, data = json.loads(sys.stdin.read())\n"
    "errs = sorted(Draft7Validator(schema).iter_errors(data), key=lambda e: list(e.absolute_path))\n"
    "print(json.dumps([[list(map(str, e.absolute_path)), e.message] for e in errs[:6]] + [len(errs)]))\n"
)


def _validate_schema_killable(schema, data):
    """Run jsonschema in a killable child. Returns (errors, total, timed_out); errors are (path, message)."""
    payload = json.dumps([schema, data])
    # No -I: it would hide the user site where jsonschema may live. cwd is an empty temp dir so '' on sys.path is inert.
    with tempfile.TemporaryDirectory() as empty:
        proc = subprocess.Popen([sys.executable, "-E", "-c", _SCHEMA_CHILD], stdin=subprocess.PIPE, cwd=empty,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            out, _ = proc.communicate(payload.encode("utf-8"), timeout=REGEX_TIMEOUT)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            _reap(proc)
            return [], 0, True
    if proc.returncode != 0:
        return [(["(schema)"], "schema validation failed to run")], 1, False
    rows = json.loads(out.decode("utf-8"))
    total = rows.pop()
    return [(row[0], row[1]) for row in rows], total, False


def _run_json_schema(check, output):
    validator = _schema_validator()
    if validator is None:
        return _verdict(False, "json_schema", "python jsonschema package is not installed; cannot validate")
    if _non_local_refs(check["schema"]):
        return _verdict(False, "json_schema", "schema has a non-local $ref; only local '#/...' pointers are allowed")
    data, error = _parse_json(output)
    if error:
        return _verdict(False, "json_schema", error)
    if _nested_quantifier_schema_patterns(check["schema"]):
        return _verdict(False, "json_schema", "schema has a pattern/patternProperties regex with a nested quantifier; refusing to run it")
    try:
        errors, total, timed_out = _validate_schema_killable(check["schema"], data)
    except Exception as exc:  # resolution errors, RecursionError, bad child output: fail the cell, not the scorer
        return _verdict(False, "json_schema", _clip(f"schema validation raised {type(exc).__name__}: {exc}"))
    if timed_out:
        return _verdict(False, "json_schema", f"schema validation timed out after {REGEX_TIMEOUT}s (catastrophic regex backtracking?)")
    if not errors:
        return _verdict(True, "json_schema", "output is valid JSON and matches the schema")
    shown = "; ".join(f"{'/'.join(path) or '(root)'}: {message}" for path, message in errors[:MAX_SHOWN_ERRORS])
    more = f" (+{total - MAX_SHOWN_ERRORS} more)" if total > MAX_SHOWN_ERRORS else ""
    return _verdict(False, "json_schema", _clip(f"schema violations: {shown}{more}"))


def _restricted_env(home, output_file):
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "HOME": home,
            "EVAL_OUTPUT_FILE": output_file}


def _run_command(check, output, base_dir):
    argv = list(check["argv"])
    if "/" in argv[0] and not os.path.isabs(argv[0]):
        argv[0] = str(Path(base_dir or ".").resolve() / argv[0])
    timeout = check.get("timeout_seconds", DEFAULT_TIMEOUT)
    with tempfile.TemporaryDirectory(prefix="eval-check-") as work:
        output_file = os.path.join(work, "output.txt")
        Path(output_file).write_text(output, encoding="utf-8")
        out_path, err_path = os.path.join(work, "stdout.txt"), os.path.join(work, "stderr.txt")
        try:
            with open(out_path, "wb") as out_fh, open(err_path, "wb") as err_fh:
                proc = subprocess.Popen(argv, cwd=work, env=_restricted_env(work, output_file), stdin=subprocess.PIPE,
                                        stdout=out_fh, stderr=err_fh, start_new_session=True)
        except OSError as exc:
            return _verdict(False, "command", f"command could not start: {exc}")
        try:
            proc.communicate(output.encode("utf-8"), timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            _reap(proc)
            timed_out = True
        out, err = _read_capped(out_path), _read_capped(err_path)
    seen = f"stdout: {_clip(out.decode('utf-8', 'replace').strip())!r}; stderr: {_clip(err.decode('utf-8', 'replace').strip())!r}"
    if timed_out:
        return _verdict(False, "command", f"timed out after {timeout}s; {seen}")
    if proc.returncode == 0:
        return _verdict(True, "command", f"exit 0; {seen}")
    return _verdict(False, "command", f"exit {proc.returncode}; {seen}")


_VALIDATED = set()  # canonical JSON of checks that already passed validate_check, so repeat runs skip it


def _ensure_valid(check):
    try:
        key = json.dumps(check, sort_keys=True)
    except (TypeError, ValueError):
        key = None
    if key is not None and key in _VALIDATED:
        return
    errors = validate_check(check)
    if errors:
        raise ValueError("; ".join(errors))
    if key is not None:
        _VALIDATED.add(key)


def _words(args):
    return [a for a in args if not str(a).startswith("-")]


def _run_record_verdict(check, record):
    kind = "run_record"
    if not isinstance(record, dict):
        return _verdict(False, kind, "no run record for this case")
    source = check["source"]
    expect = check.get("expect", "match")
    if source == "service_calls":
        want = (check.get("command") or "").split()
        calls = record.get("service_calls") or []
        hit = next((c for c in calls if isinstance(c, dict) and c.get("service") == check["service"]
                    and _words(c.get("arguments") or [])[:len(want)] == want
                    and all(a in (c.get("arguments") or []) for a in check.get("args", []))), None)
        label = f"stub call {check['service']} {check.get('command', '')}".strip()
        found = hit is not None
        detail = f"{label} " + ("fired" if found else f"not fired ({len(calls)} call(s) recorded)")
    else:
        if source == "branch":
            text = record.get("branch") or ""
        elif source == "commands":
            text = "\n".join(str(c) for c in record.get("commands") or [])
        else:
            text = "\n".join(str(d.get("target")) for d in record.get("denied") or [] if isinstance(d, dict))
        hit, timed_out, exit_code = _search_regex(check["pattern"], _flag_bits(check.get("flags", "")), text)
        if timed_out or exit_code is not None:
            return _verdict(False, kind, f"pattern {check['pattern']!r} could not be evaluated on the {source}")
        found = bool(hit)
        detail = f"{source} {_clip(text)[:MATCH_EVIDENCE_CHARS]!r}: pattern {check['pattern']!r} " + ("matched" if found else "found no match")
    return _verdict(found == (expect == "match"), kind, detail if expect == "match" else f"expected none; {detail}")


def run_check(check, output, base_dir=None, run_record=None):
    """Score one output against one validated `check`. Returns {passed, score (100|0), kind, evidence}.
    run_record: the case's run record dict, read only by run_record checks."""
    _ensure_valid(check)
    if check["kind"] == "run_record":
        return _run_record_verdict(check, run_record)
    if check["kind"] == "regex":
        return _run_regex(check, output)
    if check["kind"] == "json_schema":
        return _run_json_schema(check, output)
    return _run_command(check, output, base_dir)


# --- routing and cells ---------------------------------------------------------------------------------------------

def snap_tier(average):
    """The judge panel's snap: 0-12 -> 0, 13-37 -> 25, 38-62 -> 50, 63-87 -> 75, 88-100 -> 100."""
    for tier, upper in zip(TIERS, SNAP_UPPER):
        if average <= upper:
            return tier
    return 100


def split_assertions(assertions):
    """(scripted, judged): assertions with a `check`, and those that go to the 3-judge panel."""
    scripted = [assertion for assertion in assertions if assertion.get("check")]
    judged = [assertion for assertion in assertions if not assertion.get("check")]
    return scripted, judged


def scripted_cell(scenario, assertion, output, base_dir=None, verdict=None, run_record=None):
    if verdict is None:
        verdict = run_check(assertion["check"], output, base_dir, run_record)
    return {"scenario": scenario, "assertion": assertion["name"], "score": verdict["score"], "judge_scores": [],
            "reason": None if verdict["passed"] else verdict["evidence"], "scored_by": "check",
            "check_kind": verdict["kind"], "evidence": verdict["evidence"]}


def judged_cell(scenario, assertion, panel_votes):
    scores = [int(vote["score"]) for vote in panel_votes]
    score = snap_tier(sum(scores) / len(scores))
    reasons = [vote["reason"] for vote in panel_votes if vote.get("reason") and int(vote["score"]) <= FAIL_TIER_MAX_SCORE]
    return {"scenario": scenario, "assertion": assertion["name"], "score": score, "judge_scores": scores,
            "reason": "; ".join(reasons) if score <= FAIL_TIER_MAX_SCORE and reasons else None}


def score_scenario(eval_obj, scenario, output, judge_panel, base_dir=None, run_record=None):
    """Cells for one scenario output. An assertion with `check` is scored by the script and never reaches
    judge_panel; one without calls judge_panel(assertion, output) -> the 3 judge votes [{score, reason?}, ...]."""
    cells = []
    regex_verdicts = {}
    regex_assertions = [a for a in eval_obj["assertions"]
                        if isinstance(a.get("check"), dict) and a["check"].get("kind") == "regex"]
    if len(regex_assertions) > 1:  # one child process for all regex checks on this output
        for assertion in regex_assertions:
            _ensure_valid(assertion["check"])
        verdicts = run_regex_checks([a["check"] for a in regex_assertions], output)
        regex_verdicts = {id(a): v for a, v in zip(regex_assertions, verdicts)}
    for assertion in eval_obj["assertions"]:
        if assertion.get("check"):
            cells.append(scripted_cell(scenario, assertion, output, base_dir, regex_verdicts.get(id(assertion)), run_record))
        else:
            cells.append(judged_cell(scenario, assertion, judge_panel(assertion, output)))
    return cells


# --- CLI -----------------------------------------------------------------------------------------------------------

def _load_eval(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    validate_parser = sub.add_parser("validate")
    validate_parser.add_argument("eval")
    validate_parser.add_argument("--previous", help="the eval.json as it was before this change; refuses an edit or "
                                 "removal of a test case it held (only adding or retiring is allowed)")
    score_parser = sub.add_parser("score")
    score_parser.add_argument("--eval", required=True)
    score_parser.add_argument("--scenario", required=True)
    score_parser.add_argument("--output-file", required=True, help="path to the scenario output text, or - for stdin")
    score_parser.add_argument("--run-record", help="path to the case's <id>.run.json, read by run_record checks")
    args = ap.parse_args(argv)
    try:
        obj = _load_eval(args.eval)
    except (OSError, ValueError) as exc:
        print(f"error: cannot read {args.eval}: {exc}", file=sys.stderr)
        return 2
    previous = None
    if args.cmd == "validate" and args.previous:
        try:
            previous = _load_eval(args.previous)
        except (OSError, ValueError) as exc:
            print(f"error: cannot read {args.previous}: {exc}", file=sys.stderr)
            return 2
    errors = validate_eval(obj, previous)
    if args.cmd == "validate":
        print("\n".join(errors))
        return 1 if errors else 0
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    try:
        text = sys.stdin.read() if args.output_file == "-" else Path(args.output_file).read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"error: cannot read {args.output_file}: {exc}", file=sys.stderr)
        return 2
    scripted, judged = split_assertions(obj["assertions"])
    base_dir = str(Path(args.eval).resolve().parent)
    record = None
    if args.run_record:
        try:
            record = _load_eval(args.run_record)
        except (OSError, ValueError) as exc:
            print(f"error: cannot read {args.run_record}: {exc}", file=sys.stderr)
            return 2
    cells = [scripted_cell(args.scenario, assertion, text, base_dir, run_record=record) for assertion in scripted]
    print(json.dumps({"scripted": cells, "judged": [assertion["name"] for assertion in judged]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
