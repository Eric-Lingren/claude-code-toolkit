Scorer adapter note (slices)

The input you are scoring is NOT a pull request diff. It is a planned slice
spec: a written plan for one slice of work (title, description, acceptance
criteria, and the files or areas it expects to touch). No code has been written
yet.

Read the prompt above with these substitutions:
- `diff_excerpt` is the slice spec text. There is no unified diff, no file list
  and no `--- DIFF START ---` block.
- `stats_json` and line counts are absent or estimated. Do not penalise their
  absence; score the planned work from the description.
- Estimate the implementation complexity of building what the spec describes,
  as if the diff already existed.
- If the spec is too vague to point at anything concrete, say so in
  `explanation` and emit the `spec-only` review flag rather than guessing a
  high score.
- Review flags apply to what the plan says it will touch, not to what it
  mentions in passing.
