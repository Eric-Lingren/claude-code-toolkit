---
status: accepted
---

# Benchmark judging is isolated from the skill it judges

The simulator, the judges, and the model that rewrites a skill are all Claude models, so the benchmark can drift into a model grading its own work. Each role is cut off from what would let it game the score. Judges see the test case input and output, never SKILL.md. About 40% of each eval's test cases are held out, and the rewriter and simulator never see them or their results. The simulator sees only SKILL.md, never the benchmark's own fix notes in `learnings.md`. Judges are checked against a calibration set built from the user's real corrections (known-bad) and accepted outputs (known-good). A script, not a model, counts the votes and computes the score.

## Considered Options

- Judges from another model family. Deferred: it removes shared blind spots, but skill text and real transcripts would go to an outside provider.
- Hide all failure reasons from the rewriter. Rejected: it loses useful feedback. The held-out set catches tuning to the test instead.
- Judges see SKILL.md for context. Rejected: it brings back grading against the skill's own rules (see ADR-0008).

## Consequences

- A judge setup that passes a known-bad output or fails a known-good one is not trusted until fixed. The user spot-checks a sample of verdicts each time an eval is rebuilt.
- A new regression case is admitted only if it fails on the skill before the fix and passes after.
- Everything a benchmark needs is safe to commit to dotfiles. Real excerpts are used only from sessions about dotfiles itself; anything else, including work content, is rewritten generically. Any of the user's machines can run any benchmark.
- If held-out scores fall well below tuning scores, that is direct evidence the improve loop is tuning to the test.
