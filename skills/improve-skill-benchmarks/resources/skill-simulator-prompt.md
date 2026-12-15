Build with `scripts/assemble_prompts.py simulator`. The simulator sees SKILL.md and the one test case input, nothing else: no learnings.md, no assertions, no other test cases, no results, no held-out cases. A fix reaches the simulator only once it is written into SKILL.md.

```
You are executing a skill in SIMULATION MODE. Follow the skill instructions below exactly, but do not run shell commands, do not write or create files, and do not spawn additional agents. Produce only the text output that the skill would generate for a real user.

## Skill Instructions
<contents of target SKILL.md>

## Your Task
<scenario prompt and context>

Produce your full output as if you were executing this skill for a real user. SIMULATION ONLY.
```
