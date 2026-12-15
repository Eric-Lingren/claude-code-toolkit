---
status: accepted
---

# A skill's benchmark score measures user acceptance, not rule-following

A skill's benchmark score estimates how often the skill returns output the user accepts with no corrections. It no longer measures whether the output follows the skill's own SKILL.md. Evals used to be drafted from SKILL.md rules and graded on 5-anchor rubrics, so a skill was graded against itself: to-seed scored 99 while the user kept correcting it. Real corrections, captured as learnings, are the only ground truth from outside the model, so the score is built from them.

## Considered Options

- Keep grading conformance to SKILL.md. Rejected: circular, and blind to mistakes the rules never named.
- Grade only whether the next step succeeds (the seed parses, the build passes). Kept as scripted validity checks inside the acceptance score, not as the whole score. It fits pipeline skills only.
- Relative-only scores (before vs after one commit). Rejected: slow drift below the noise floor on every commit is never flagged. Scores are absolute, compared on the test cases two runs share.
- Five graded anchors per assertion. Rejected: a correction either happens or it does not, and LLM judges agree far more on one narrow yes/no.

## Consequences

- Every assertion is pass/fail and names its correction kind and at least one real correction. One that cannot is cut.
- Each correction kind that applies to a skill carries equal weight, so no single kind can dominate the score. A kind applies once the skill has 3 real corrections of it.
- Test cases are only added or retired, never edited. A growing eval keeps one unbroken trend.
- Only skills with 10 or more usable corrections get an eval. The three older evals built from SKILL.md alone (grill-with-docs, to-spec, improve-skill-benchmarks) are retired.
- Every existing eval is rebuilt. Scores from before the rebuild are not comparable to scores after.
