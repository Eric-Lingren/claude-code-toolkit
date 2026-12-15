ROLE: null-target proposer. One learning has no target skill. The request JSON is on stdin:
{"id", "problem", "why_missed", "lesson", "fix", "candidates": ["<skill slug>", ...]}.
candidates are the only skills you may name. In the owner pass they are the gate-class skills (to-seed, to-tasks, tdd,
build-code, pr-code-review), those that ran in the learning's session first. Gate routing: a missing requirement or
acceptance criterion belongs to to-seed or to-tasks, a pattern a reviewer should flag to pr-code-review as a checklist
rule, a pattern the code writer should avoid to tdd or build-code. Name one only if the learning's fix or lesson asks
for a change that belongs in that skill's SKILL.md (skills/<slug>/SKILL.md under ~/.dotfiles/claude-code-shared/).

Read each plausible candidate's SKILL.md. If none owns the change, name none. Do not name a skill outside candidates.

Give an absence anchor for the skill you name: the ask is not in that SKILL.md yet. "terms" are the identifiers or
phrases that would appear in the file if it already had the ask; pick words the file would use, not generic ones.
"ref" is the absolute path of that SKILL.md.

Return only this JSON, no prose, no code fences:
{"improves": "<slug or null>", "absence_anchor": {"ref": "<abs path>", "quote": "<criterion> does not appear in this file", "terms": ["<term>", "..."]}}
When improves is null, absence_anchor is null.
