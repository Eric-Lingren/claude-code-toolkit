---
status: accepted
---

# Benchmark runs cover the whole skill workflow

The to-seed pilot showed that the benchmark sandbox could not run most eligible skills in full. It denied the Agent tool, Bash and Write, so 8 of 11 eligible skills could not start their subagents, and tool-heavy skills were tested only at decision points. The user's core pipeline skills need a benchmark that measures the whole skill, so that applied learnings can be shown to improve them. Each benchmark run therefore covers the whole workflow. Subagents are allowed once a safety check proves they inherit the run's tool denials. Writes and commands run inside the run's throwaway worktree. Outside services (such as CircleCI, Linear and GitHub) are replaced by a service stub that records each call and returns a sample response, so a test case can check that the expected calls fired. A crash counts as output the user would not accept, so it fails the test case.

This supersedes two rules in seed `20261118-0009-skill-benchmark-trust.json`: that tool-heavy skills are covered only through next-turn test cases at decision points, and that execution failures are out of scope.

## Considered Options

- Benchmark only the skills that run without subagents. Rejected: improvements could then be tracked on only a subset of skills, and the pipeline skills that matter most would be left out.
- Benchmark only the parts of a skill that run without subagents. Rejected: a score over part of a skill does not measure the skill, so it is not a valid benchmark.
- Keep the Agent tool denied until some later effort. Rejected: nothing blocks the safety check, and it is small.

## Consequences

- Before Agent is re-allowed, a real run must show that a subagent cannot call Bash, Write or MCP tools outside what the run permits. If the command-line deny list does not carry into subagents, the deny rules move into a settings file and the check runs again. This resolves the TODO in `scripts/learnings-lane/config.py`.
- The user's own safety hooks load at user level (`~/.cch/settings.json`). They still run in benchmark runs, because the run strips only the worktree's own `.claude/` and `.mcp.json`. The safety check also confirms that the hooks fire inside subagents.
- Test cases cost more, since a skill's subagents run every time (to-seed starts 4 reviewer subagents per run). Cost is measured and reported per step and model, not capped.
- Process mistakes (wrong branch, blocked commands, worktree mix-ups) can now be reproduced, so process returns as a correction kind.
