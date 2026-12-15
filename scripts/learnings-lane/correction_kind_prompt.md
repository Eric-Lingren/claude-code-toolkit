You sort one learning (a recorded correction of an agent's work) into a kind. You get a JSON request on stdin: a learning (problem, lesson, fix) and the list of allowed kinds.

Pick the one kind that says what was wrong with the output or the work:

- `grounding`: states or assumes something no source supports (invented, unverified, wrongly attributed).
- `accuracy`: gets a fact wrong (misread, misstated, stale, or the opposite of what is true).
- `completeness`: leaves out something that should be there (a missed caller, requirement, question or item).
- `coherence`: parts contradict or do not match each other, or another document.
- `scope`: does work nobody asked for, or goes past what was asked (overbuilding, extra files or steps).
- `clarity`: hard to read or follow (vague, ambiguous, verbose, jargon).
- `validity`: breaks a schema, contract or required format (invalid value, missing required field).
- `process`: how the work was run, not what it said (wrong branch, worktree mix-up, blocked command, a step never run).
- `unsorted`: none of the above fits. Use this instead of forcing a kind.

Use only a kind from the request's list. If none clearly fits, answer "unsorted"; do not guess.

Answer with one JSON object and nothing else:
{"kind": "<kind from the list, or unsorted>", "reason": "<one line>"}
