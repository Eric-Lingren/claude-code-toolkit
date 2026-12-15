---
name: improve-skill-learnings
description: >
  Apply captured learnings from unified-learnings.jsonl to their target skill,
  agent, process, or contract files. Shows a ranked table of targets, lets the
  user pick one or "run all" (offered when TOTAL ≤ 10). A picked target with
  ≤ 10 learnings also offers "run all" for that target. Validation is lazy —
  runs per-learning just before drafting, not upfront in batch. Run-all loops
  through every target and learning automatically with a y/n per diff. Covers
  all four improves_type values: skill, agent, process, contract. For a skill
  with an eval.json it also proposes a test case (a scenario plus scripted
  assertions) beside the diff, approved together with it.
model: sonnet
effort: high
invokedBy: human
---

# Improve Skill Learnings

Apply captured learnings from `unified-learnings.jsonl` to their target files.

## Step 1: Load and filter learnings

Run the following to load all `status == "captured"` entries. Entries with no
`status` field are treated as `captured` (legacy entries predate the field).

```bash
python3 - <<'PYEOF'
import json, os
from collections import defaultdict
from datetime import datetime, timezone

path = os.path.expanduser(
    "~/.dotfiles/claude-code-shared/learnings/unified-learnings.jsonl"
)
entries = []
try:
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    e = json.loads(line)
                    if e.get("status", "captured") == "captured":
                        entries.append(e)
                except json.JSONDecodeError:
                    pass
except FileNotFoundError:
    pass

groups = defaultdict(list)
for e in entries:
    key = e.get("improves") or "__unassigned__"
    groups[key].append(e)

now = datetime.now(timezone.utc)

def age_str(items):
    oldest = None
    for e in items:
        ts = e.get("timestamp")
        if ts:
            try:
                dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                if oldest is None or dt < oldest:
                    oldest = dt
            except (ValueError, TypeError):
                pass
    if oldest is None:
        return "?"
    days = (now - oldest).days
    if days < 1:
        return "<1d"
    if days < 14:
        return f"{days}d"
    weeks = days // 7
    if weeks < 9:
        return f"{weeks}w"
    return f"{days // 30}mo"

sorted_groups = sorted(groups.items(), key=lambda x: -len(x[1]))

print(f"TOTAL={len(entries)}")
for rank, (target, items) in enumerate(sorted_groups, 1):
    display = target if target != "__unassigned__" else "(unassigned)"
    itype = items[0].get("improves_type", "—")
    ids = ",".join(e["id"] for e in items)
    print(f"RANK={rank}|TARGET={target}|TYPE={itype}|COUNT={len(items)}|OLDEST={age_str(items)}|IDS={ids}|DISPLAY={display}")
PYEOF
```

Parse the output into a ranked table:

```
Rank | Target              | Type     | Learnings | Oldest
-----|---------------------|----------|-----------|-------
  1  | debug               | skill    | 4         | 3mo
  2  | to-seed             | skill    | 3         | 2w
  ...
  N  | (unassigned)        | —        | 2         | 5d
```

If `TOTAL=0`, print:

```
No captured learnings found. Nothing to do.
```

And stop.

## Step 2: User selects target (or "run all")

Ask the user which target they want to improve. Accept a rank number or a slug
name. Wait for the response.

**Run-all option:** When `TOTAL ≤ 10`, include a "Run all (N learnings)" option.
When selected, set `run_all = true` and skip to **Run-all mode** below — no
further target selection prompts appear.

If you use AskUserQuestion, pass at most 4 options (the tool maximum). When
run-all is offered, it takes one slot (pass it first). Pass the top 3 targets
in the remaining slots. Lower-ranked targets stay reachable via the built-in
"Other" free-text option.

Collect all captured entries for the selected target (by their `id` values from
step 1).

**Auto-triage (before the picker shows).** When a target is picked, run
`python3 ~/.dotfiles/claude-code-shared/scripts/learnings-lane/interactive_run.py pick <target> <scratchpad>/triage.json`.
It runs the validator only over the target's backlog (no splitting, no drafting) and prints one summary.
Rows triaged in the last 30 days (`triaged_at`) are skipped. Ask one y/n. On `y` run
`interactive_run.py apply <scratchpad>/triage.json`: it writes the stale, invalid, retarget and
needs-human-review marks and stamps `triaged_at` on every row checked. On `n` run nothing: every row stays
`captured` and nothing is stamped. The same summary also covers the owner pass: triage is the caller of
`scripts/learnings-lane/null_target_retry.py`, which runs over the untargeted rows (`improves` null, about 83 on
the first triage). Its candidates are the gate-class skills (to-seed, to-tasks, tdd, build-code,
pr-code-review), a skill in the row's `skills_run` tried first. The script-grounded absence anchor and the independent judge both
have to pass: such a row gets that owner and is promoted from `candidate` to `confirmed` on `y`; any other row stays
`candidate` and unowned. Nothing is applied in the owner pass, and it is still the one y/n. `triaged_at` caches it,
so a second triage skips the rows already stamped. If the script says "Nothing to triage", ask nothing. There is no standalone
triage subcommand. Then reload the target's rows (Step 3) and show the picker.

**Explain the triage question in plain English.** Do not paste the raw script output or the id list as the
question. The user must be able to answer without knowing the terms. Say, with the counts from this run:

- This is a cleanup of the backlog before any fix is drafted. No skill file is edited.
- How many of the target's learnings were checked, and what would be marked (stale, invalid, moved to another
  owner, needs a human look). If all were skipped, say they were already checked in the last 30 days.
- How many learnings that had no owner would get one, as a count per skill, and how many stay unowned.
  "Candidate to confirmed" means the lesson passed a script check and an independent judge.
- `y` saves those labels in `unified-learnings.jsonl` and records the rows as reviewed. `n` saves nothing.
  Either way the next step is picking a learning to apply.

Count the per-skill numbers from the output lines. Show ids only if the user asks.

### Run-all mode

When `run_all = true`:

1. Work through targets in rank order. Skip `__unassigned__` targets unless
   that is the only one.
2. For each target, run the auto-triage above as the target is reached (one y/n per
   target), then print a progress header:
   `--- Target <X>/<Y>: <slug> (<N> learnings) ---`
3. Iterate through the target's learnings using the pick-one loop (Steps 5–7).
   Lazy per-learning validation (Step 4) still applies — each learning is
   validated when it comes up in the loop, not upfront.
4. After all learnings for a target are exhausted (applied, skipped, or
   discarded), advance to the next target automatically. No prompt between
   targets.
   A learning retargeted mid-pass to a target outside the original rank list
   is deferred to the next run-all pass. Include it now only if the user
   explicitly asks.
5. After all targets are done, go to Step 8 (summary).

## Step 3: Fetch entry fields (no upfront validation)

Skip batch validation. Each learning is validated lazily in Step 4 when the
user selects it. This keeps parallel agent output out of the session context.

Step 1 prints only IDs. Fetch the numbered picker lines for the target's
captured entries. Set `<slug>` to the selected target (`__unassigned__` for
unassigned). In run-all mode, rerun this for each target.

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/learnings-lane/interactive_run.py list '<slug>'
```

Each output line is one entry: its number and `problem`, with ` [inferred lesson]`
on candidate rows. Step 5 shows these lines as-is. The pipeline reads the full
rows itself from the learnings file, so never paste or paraphrase entry fields
into a prompt.

Then go to Step 5.

## Step 4: Validate (a stage of the interactive pipeline, run per pick from Step 5)

Validation is not a prompt in this file. The pipeline script runs the validator
with `~/.dotfiles/claude-code-shared/scripts/learnings-lane/validator_prompt.md`,
the single definition of done for a learning. Do not
copy that prompt here and do not spawn your own validation agent.

You do not call a stage by hand. Step 6 runs the whole pipeline in one command:
split into requirements, validate, draft. This step
only describes what the validator verdicts mean for the learning row.

| Verdict | What the pipeline does |
|---------|------------------------|
| `valid`, `partial` | drafts the requirement against the resolved file |
| `already_present` | needs a quote the script confirms; the row becomes `stale` at apply |
| `no_longer_relevant` | the row becomes `stale` at apply |
| `invalid`, `no_applicable_target` | the row becomes `invalid` at apply |
| `misrouted` | the row is retargeted at apply (status stays `captured`) |
| anything unusable | `needs-human-review`; never mapped to stale |

None of these row changes happen while you validate. They are listed in the
proposal and written only after the user approves (Step 7). A requirement the
drafter could not do is listed under **Not applied**; the learning is still
proposed with the requirements that were drafted, and you review every diff. A
learning where nothing was drafted stays `captured`.

## Step 5: Pick-one loop — show learnings and let user choose

Display ALL captured learnings for the target as a numbered sub-list (no
pre-filtering). Show only the `problem` field per entry (one line each),
taken from the Step 3 list output. A row whose `confidence` is `candidate` gets
the suffix ` [inferred lesson]` (`interactive_run.py list <target>` prints the lines this way). Candidate rows are
otherwise treated like confirmed rows: selectable and applied through the same path.
These have not been validated yet — validation runs when one is selected.

```
Learnings for <target> (<N> remaining):

  1. filename versioning double-encoded when internal schema_version exists
  2. cleanup step uses shell rm, blocked by destructive-fs hook
  3. accuracy persona silently returns empty on large transcripts

Pick a learning to apply (number), or "done" to stop:
```

**Target run-all option:** When the target has ≤ 10 remaining learnings and
global run-all is not active, also offer "Run all <N> for <target>". This
applies even when the global `TOTAL > 10` hid the Step 2 run-all option. If you
use AskUserQuestion, pass this option first and fill the remaining slots with
the top learnings. When selected, set `target_run_all = true`. Then work
through every remaining learning in list order: Step 6, then Step 7. Do not show the picker between learnings. Each diff still gets its own y/n.
When the list is empty, go to Step 8.

**Theme clusters (interactive):** When a target has more than 10 remaining
learnings, group them by shared theme (for example, "invented or overstated
claims in synthesis") and offer each group of 3 or more as a pick, such as
"Cluster: <theme> (<N> learnings)". The numbered list stays reachable. When a
cluster is picked:

1. Run Step 6 once with every member id. Stale, invalid and retargeted members
   drop out of the diff without blocking the rest.
2. Present one combined requirements list and diff and one y/n. On `y`, run Step 7: one
   commit, each member marked `applied`.
3. A member that needs a change in a file other than the target, such as a
   script or an agent prompt, is not folded into the diff. List it under
   **Side fixes (not applied)** in the presentation, and repeat the list in
   the Step 8 summary. Leave it `captured` if the side fix is its only substance.

Wait for user response. If "done" or equivalent, jump to Step 8 (summary).

When the user picks a number: run **Step 6** for that learning. The pipeline
validates it (Step 4 describes the verdicts) and the proposal shows the outcome.

## Step 6: Run the pipeline and show the requirements and diff

Run the pipeline for the learning (or the members of a theme cluster) in one
command. It writes a proposal file and prints the requirements and the diff. It writes
nothing else: no target file, no commit, no learning row.

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/learnings-lane/interactive_run.py \
  propose <target> <id1,id2,...> <scratchpad>/proposal.json
```

`interactive_run.py` imports the shared pipeline modules (`requirement_split`,
`validator_stage`, `requirement_drafter`). The drafter prompt is
`scripts/learnings-lane/drafter_prompt.md`. Always use the script. Drafting a diff
inline in your own turn is a process violation, because the drafter works from
the file and the learning alone. Do not paste or paraphrase either prompt here.

To show the proposal again: `interactive_run.py show <scratchpad>/proposal.json`.

For a theme cluster, pass all member ids to one `propose` call. The drafter
consolidates by requirement, one at a time per file. A member that needs a change
in a file other than its target (a script, an agent prompt) is listed under
**Not applied**; repeat that list under **Side fixes (not applied)** in the Step 8
summary.

Before presenting, check contract edits for type drift. If the target is a
contract `.md` and the diff changes a field's type or shape, grep that field
name in the contract's JSON schema counterpart under `contracts/` (for example
`refutation-schema.json`). Also grep `scripts/` for consumers that read it.
If the schema or a consumer still expects the old shape, flag the mismatch
with the diff. Ask whether to extend the change to those files. Skip this
check for wording-only contract edits.

Bash output is collapsed in the user's terminal, so the user cannot see it.
Copy the full script output into your own reply text before asking for approval.
Never summarize hunks, never write "see diff above", and never ask the y/n
question until every `diff` fence is in your message. Do this on every
approval prompt, including each learning in a run-all loop.

Present the script output as printed: the **Requirements** (each requirement
drafted, with its file), the **Not applied** list, then one numbered section per
file with its hunks in a `diff` fence, then the **Proposed test case** when the
script printed one (see below). After the last section add a short
**My take** list (2 to 4 bullets): soft spots, a hunk worth dropping, risks.

### Test case for a skill with an eval.json

When the target is a skill that has a real benchmark definition
(`skills/improve-skill-benchmarks/runs/<skill>/eval.json`, a skill is
scorable when that file has 5 or more scenarios, `config.scorable` in `config.py`) **and the skill has 10 or more usable
corrections** (`eval_case.eligible`, which reuses `eval_eligibility.compute_eligible`), `propose` also drafts one test case for the
situation the learning is about: one scenario plus 1 to 3 assertions. The
drafting is a headless call restricted like the other drafter calls (Read, Grep
and Glob only, `dontAsk`, a timeout), made by the script from
`scripts/learnings-lane/test_case_prompt.md`. Do not draft a test case inline in
your own turn.

- **Prefers `check` assertions.** An assertion that a script can decide from the
  skill's output (`regex`, `json_schema`; the drafter never writes a `command`
  check) carries a `check` and needs no rubric. A judged rubric assertion
  appears only when no script can decide it. The `check` formats are in
  `skills/improve-skill-benchmarks/resources/eval-json-example.md`.
- **Assertions apply to every scenario** in the file, so each one is a property
  any correct run of the skill has; the new scenario is the situation that
  tempts the skill to break it.
- **Validated before it is shown.** The script checks the draft with the
  `eval_checks.py validate` logic on the merged file. A draft that fails is
  dropped: the output says `None proposed.` with the reason, and the diff
  proceeds without a test case.
- **Shown beside the diff.** The output lists the scenario, each assertion (and
  whether it is scripted or judged) and the `eval.json` diff. One `y` approves
  the diff and the test case together. A cluster gets one test case for the
  whole proposal.
- **Below 10 corrections, no benchmark steps.** The learning is still applied
  to the skill, but no test case is drafted and no background benchmark starts.
  When the skill crosses 10, `scripts/learnings-lane/eval_backfill.py` builds
  test cases from all its corrections, already-applied ones included, each
  checked with `admission_gate.admit` (fails before the fix commit, passes after).
- **No `eval.json`, no test case.** A skill without one, and the three stubs
  (`run-tasks`, `run-task-followups`, `tasks-to-linear`), print no test case
  section and are never written to. Do not write evals for them.
- **Nothing is written at propose time.** `eval.json` changes only at apply.

```
Apply? [y/n]
```

Wait for response.

- `y` to the diff but `n` to the test case: run Step 7 as
  `... apply <scratchpad>/proposal.json no-test-case`. `eval.json` stays
  byte-identical.
- `n` or rejection: Print "Skipped." Run nothing else. Every learning row and
  every `eval.json` is unchanged. Jump back to Step 5 (show remaining list without the skipped one).
- `y` or acceptance: Proceed to Step 7.

## Step 7: Apply after approval, then loop

Only after `y`. Apply from the proposal file, never from a diff you retyped:

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/learnings-lane/interactive_run.py \
  apply <scratchpad>/proposal.json
```

The script refuses if a target file (or the `eval.json`) changed since the
proposal. Otherwise it writes the files, adds the approved test case to the
skill's `eval.json` (an atomic replace, in the same commit), makes one commit
carrying a single `Learning-Ids` trailer, then updates the learning rows through
`update-learning.py`: the stored requirements, `applied`, and the stale, invalid,
retarget and needs-human-review marks from Step 4. A refused apply is a drafting
problem, not a problem with the learning: leave the rows `captured`, run `propose`
once more, and if it refuses again report the error and skip. Jump back to Step 5.

**Background benchmark.** When the apply commits to a scorable skill (an `eval.json`
with 5 or more scenarios), `apply` queues the commit in `benchmark-pending.json` in
the lane state dir. It starts no model run. The first apply of the session records
its parent as the base; each later apply moves the head forward. The whole session
is scored once, in Step 8, not once per commit. A skill that is not scorable queues
nothing. The post-merge hook never starts a benchmark.

**Write-back discovery.** `apply` commits on the current branch and opens no PR. The
lane's write-back (`lane_writeback.py`) makes no gh call: it reads the change records
(`attribution/change-records/`) whose lane is `learnings`. A record gets that lane from
the `Learning-Ids` trailer `apply` writes, so a direct commit on main and a rebase-merged
PR are verified the same way once the commit reaches main and the post-merge job has
written its record. No branch name or PR label is needed. Dotfiles PRs are merged with
rebase merge only: each apply commit lands on main as its own commit, with its own change
record, so its learnings get their own `merged_sha`. A rebased commit has no `(#N)`
subject suffix, so its record has no `pr:` ref and no CI snapshot, and write-back sets no
`pr_url`. Theme clusters stay: members share one diff, one commit and one `merged_sha`.

**When `merged_sha` appears.** Only after the apply commit reaches `main` and a pull or merge
runs the post-merge hook in the main checkout (`.githooks/post-merge`, active through
`core.hooksPath`). The record writer scans the first-parent line of `main` only, so an apply
commit that sits on a feature branch (for example `feat/skill-benchmark-trust`) is not picked
up before the merge: the row stays `applied` with no `merged_sha`. A rebase merge sets
`merged_sha` to the rebased commit on `main`, one per apply commit; the branch commit's own
sha is never used. What the user must do: merge the branch to `main` with rebase merge
("Rebase and merge" on GitHub, which keeps each commit's `Learning-Ids` trailer), then pull
in the main checkout so the hook runs. If the merge takes longer than 7 days after the apply,
the row goes back to `captured` (its stored quote is kept) and a late merge still verifies it.
Run the job by hand with `scripts/attribution/commit-change-records.sh` then
`scripts/learnings-lane/lane_writeback.py --no-push`. The hook job needs `jsonschema` for
`/usr/bin/python3` (`pip3 install jsonschema`), or it writes no records.

**Auto-loop:** Remove the applied learning from the list. If learnings remain
for the current target, jump back to Step 5 and show the updated list. When
`target_run_all = true`, skip the list and run the pipeline for the next
learning. If none remain, print "All learnings for <target> done." then:
- In single-target mode: continue to Step 8.
- In run-all mode: advance to the next target (Step 2 run-all logic).

## Step 8: Summary report

First, start the session's one background benchmark per queued skill. Run it once,
here, after the last apply of the session (single-target and run-all alike):

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/learnings-lane/interactive_run.py benchmark
```

It prints `benchmark started: <skill> <base>..<head>` per skill, or `no pending
benchmark`. Each run is detached: it scores base and head against the post-apply
`eval.json` and stores the result under head in `benchmarks.json`. Runs hold a lock,
so they go one at a time. Unfinished cases are dropped, and before and after are
compared on the cases both finished (at least 80% of them). A run stops starting
cases once it hits the usage limit. A drop larger than the skill's noise-floor
threshold is recorded as dropped. The run uses your session's model access.

Then re-read unified-learnings.jsonl to tally the remaining backlog:

```bash
python3 - <<'PYEOF'
import json, os
from collections import defaultdict

path = os.path.expanduser(
    "~/.dotfiles/claude-code-shared/learnings/unified-learnings.jsonl"
)
groups = defaultdict(int)
try:
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    e = json.loads(line)
                    if e.get("status", "captured") == "captured":
                        key = e.get("improves") or "(unassigned)"
                        groups[key] += 1
                except json.JSONDecodeError:
                    pass
except FileNotFoundError:
    pass

for target, cnt in sorted(groups.items(), key=lambda x: -x[1]):
    print(f"  {target}: {cnt}")
PYEOF
```

Display:

```
Summary for <target>:
  Applied: N  (one commit each)
  Skipped: N  (user declined)
  Retargeted: N  (moved to correct owner, still captured)
  Stale:   N  (marked stale, filtered before picker)
  Invalid: N  (marked invalid, filtered before picker)

Remaining backlog (<M> total across all targets):
  <slug1>: N learnings
  <slug2>: N learnings
  ...
  (unassigned): N learnings
```

If the backlog is empty, print "Backlog clear. No remaining captured learnings."

<!-- learning-capture:start -->
Read and execute `~/.dotfiles/claude-code-shared/resources/learning-capture.md`.
This skill's slug is `improve-skill-learnings`.
<!-- skill-done: improve-skill-learnings -->
<!-- learning-capture:end -->

## Step 9: Final outcome line

Any suggestion for the user at the end of the session (a side fix, a follow-up, a
next target) is printed as plain text. Never use AskUserQuestion for it.

After the learning-capture agent finishes (or while it runs in background),
print a single concise outcome line so the user sees the result without scrolling
back. Format:

```
<target>: <N> applied, <N> skipped, <N> retargeted, <N> stale, <N> invalid. Backlog: <M> remaining.
```

This is the LAST thing printed. It must appear after the learning-capture tail
block, not before it.
