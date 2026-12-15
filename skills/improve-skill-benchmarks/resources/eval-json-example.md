# Eval JSON Example

An eval.json holds two arrays: `scenarios` (test case inputs) and `assertions` (pass/fail checks on the output). A test case is a scenario plus its test case assertions; it is the unit that is added, held out or retired.

## Test case format

A scenario (the test case input) carries the case-level fields:

```json
{
  "name": "snake_case_scenario_name",
  "prompt": "The full prompt/task to give the skill",
  "context": "One or two sentences on what the scenario tests",
  "source_id": "the learning or mistake-group id this case came from",
  "correction_kind": "scope",
  "held_out": false,
  "retired": false
}
```

- `source_id` (required): the learning or mistake-group id the case was built from.
- `correction_kind` (required): snake_case name of what was wrong with the output, for example `grounding`, `accuracy`, `completeness`, `coherence`, `scope`, `clarity`, `validity`.
- `held_out` (required, true or false): the side. Fixed when the case is added, never moved. Held-out cases are used only for scoring; the rest are the tuning set.
- `retired` (optional, true or false): a retired case is left out of later scores but kept with its history. Absent means false. A case is never added already retired.

## Assertion format

Every assertion is pass/fail: would the output draw this correction, yes or no. There is no rubric and no score scale. An assertion without a `check` goes to the judges, who vote pass or fail on its `description` (2 of 3 decides), so write the description as one yes/no property of the output.

```json
{
  "name": "snake_case_short_name",
  "description": "A single yes/no property the output must have.",
  "scope": "test_case",
  "scenario": "snake_case_scenario_name",
  "correction_kind": "scope",
  "correction_ids": ["the learning id the assertion comes from"]
}
```

- `scope` (required): `general` runs on every test case in the eval and names no `scenario`; `test_case` runs only on the scenario named in `scenario`, which must exist in the file.
- `correction_kind` (required): snake_case, as for a scenario.
- `correction_ids` (required): at least one real correction (learning) id, each a non-empty string, no duplicates. An assertion with no kind or no correction id is rejected.
- `description` is required. `weight` (a number above 0) and `hard_gate` (true or false) are optional.
- A `rubric` is rejected. Unknown fields are rejected.

## Added or retired, never edited

Test cases are only added or retired. Once a case is in the file, its scenario and its assertions never change; a fixed case is a new case. The only allowed change to an existing scenario is `retired: false` (or absent) to `retired: true`. A case is never removed, and a retired case does not come back. Check a change against the old file with `scripts/eval_checks.py validate <new eval.json> --previous <old eval.json>`; `check_case` in `scripts/learnings-lane/eval_case.py` validates a drafted case before it is added.

## Legacy entries

A file written before this format may still hold scenarios and assertions with none of the new fields, and assertions with a 5-tier `rubric`. They validate until the eval is rebuilt. As soon as an entry carries any new field it must carry all the required ones and, for an assertion, no rubric. When `--previous` is given, every new entry must use the new format.

## Scripted assertions (`check`)

An assertion may carry an optional `check` object. An assertion with a `check` skips the LLM judges: `scripts/eval_checks.py` scores it (100 on pass, 0 on fail) and records evidence. An assertion without a `check` goes to the 3-judge panel as pass/fail. `weight` and `hard_gate` still apply (a scripted fail scores 0, which trips a hard gate).

Unknown fields inside `check` are rejected. Validate with `scripts/eval_checks.py validate <path to eval.json>`.

### Regex

```json
{
  "name": "has_step_headings",
  "description": "Output numbers its steps.",
  "scope": "general",
  "correction_kind": "completeness",
  "correction_ids": ["learning-id"],
  "check": {"kind": "regex", "pattern": "^Step \\d+:", "flags": "m", "expect": "match"}
}
```

`pattern` is a Python regex run with `re.search` over the whole output. `flags` is optional, any of `i`, `m`, `s`. `expect` is optional: `match` (default, pass when found) or `no_match` (pass when absent).

### JSON schema

```json
{
  "name": "returns_task_json",
  "description": "Output is a JSON object with an integer id and a tags array.",
  "scope": "general",
  "correction_kind": "validity",
  "correction_ids": ["learning-id"],
  "check": {"kind": "json_schema", "schema": {"type": "object", "required": ["id", "tags"],
            "properties": {"id": {"type": "integer"}, "tags": {"type": "array"}}}}
}
```

The output must parse as JSON (the whole text, otherwise the first fenced json block) and validate against `schema` (draft-07 keywords). Needs the Python `jsonschema` package; without it the check fails with that evidence.

### Command

```json
{
  "name": "plan_file_lints_clean",
  "description": "Output passes the repo's plan linter.",
  "scope": "general",
  "correction_kind": "validity",
  "correction_ids": ["learning-id"],
  "check": {"kind": "command", "argv": ["./checks/lint_plan.sh"], "timeout_seconds": 10}
}
```

- `argv` is an array run directly, never through a shell. A relative `argv[0]` that contains a `/` resolves against the directory of the eval.json.
- The output arrives on stdin and as a file whose path is in `$EVAL_OUTPUT_FILE`. It is never placed in `argv` or in any shell string.
- Pass or fail comes from the exit status: 0 passes, any nonzero exit fails. A timeout, a missing program or a launch error also fails.
- `timeout_seconds` is optional: default 10, at most 60. The process group is killed on timeout. stdout and stderr are captured (2000 chars each) into the evidence.
- The command runs in a fresh empty temp directory with only `PATH`, `LANG`, `HOME` (that temp directory) and `EVAL_OUTPUT_FILE` in its env. This is a restricted env and cwd, not a sandbox.
- eval.json is trusted input: a command check runs whatever the file names, with the user's permissions. Only commit command checks you would run by hand.

### Evidence

A scripted verdict is a cell in the same shape as a judge cell (`scenario`, `assertion`, `score`, `judge_scores`, `reason`), plus `scored_by: "check"`, `check_kind` and `evidence` (the match, the schema errors, or the exit status with captured output). `judge_scores` is `[]`. `reason` carries the evidence for a failing cell and is null for a passing one.
