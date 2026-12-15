# Shared Attribution Capture Block

For each confirmed issue/root-cause found this run: run this block BEFORE printing
the closing suggestion or handoff. Fires once per confirmed item — not once per
session. Skip false positives.

Collect available repo pointers from context:
- `transcript_path`: resolve via bash before spawning the agent:
  ```bash
  CLAUDE_CONFIG_DIR="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
  encoded_cwd=$(pwd | sed 's|[./]|-|g')
  transcript_path="${CLAUDE_CONFIG_DIR}/projects/${encoded_cwd}/${CLAUDE_CODE_SESSION_ID}.jsonl"
  echo "$transcript_path"
  ```
  Run this command and capture the output. Pass the resulting absolute path
  explicitly in the agent prompt. Do not assume the path — derive it.
- `branch`: current git branch name (run `git rev-parse --abbrev-ref HEAD` if needed)
- `pr_url`: PR URL being reviewed, or merged PR URL if this session followed a merge
- `seed_path` and `tasks_path`: resolve both from the branch before spawning. Review task
  files carry no seed, so the session alone cannot supply them:
  ```bash
  ~/.dotfiles/claude-code-shared/scripts/attribution/branch-to-seed.py "<branch>"
  ```
  Exit 0 prints JSON `{"branch", "seed_path", "tasks_path"}`; pass both values on. Exit 1
  means the branch has no seed: omit both and spawn anyway.

Spawn the `attribution-tracer` agent (`subagent_type: attribution-tracer`) with:
- `issue_description`: the confirmed issue or root cause description
- `fix`: the fix applied or recommended
- `transcript_path`: the resolved absolute path from above (required —
  attribution-tracer will fail-fast if absent or unreadable)
- `seed_path`: from the lookup above (omit on exit 1)
- `tasks_path`: from the lookup above (omit on exit 1)
- `branch`: current branch
- `pr_url`: when available

The attribution-tracer walks the provenance chain backward to find the earliest
escape point, drafts a v2 attribution record, and passes it to the
`artifact-grounding-judge` agent for verification. The judge writes to
`learnings/unified-learnings.jsonl` if grounded.
