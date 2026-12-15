# Consistency Assertion Templates

These three are templates, not forced entries. They have no special status: they are pass/fail assertions like any other, and any of them may carry a `check`. Keep a template for a skill at rebuild only when that skill's real corrections back it (a correction of kind `coherence`). A kept template goes through the general-assertion review. Adapt the description to the skill's domain; the name may be kept or changed.

```json
{
  "name": "number_consistency",
  "description": "Pass when every count, quantity, list length, and numeric reference in the output is consistent. If the output says '5 items' then exactly 5 items appear, and step numbers are sequential with no gaps or duplicates. Fail on any mismatch.",
  "scope": "test_case",
  "correction_kind": "coherence",
  "correction_ids": ["<id of the backing correction>"]
},
{
  "name": "no_contradictions",
  "description": "Pass when no statement in the output contradicts another, instructions do not conflict, and constraints stated in one section are honored in every other. Fail on any contradiction.",
  "scope": "test_case",
  "correction_kind": "coherence",
  "correction_ids": ["<id of the backing correction>"]
},
{
  "name": "plan_cohesion",
  "description": "Pass when the plan or sequence is cohesive from start to finish: each step builds on the prior ones, dependencies are introduced before use, and there are no orphaned steps or gaps. Fail on any orphaned step, circular dependency, or gap the reader must guess across.",
  "scope": "test_case",
  "correction_kind": "coherence",
  "correction_ids": ["<id of the backing correction>"]
}
```

Fill `scenario` per the format in `resources/eval-json-example.md`. When a deterministic rule is available (for example a regex on step numbering), add a `check` and the assertion is scored by script with no judge.
