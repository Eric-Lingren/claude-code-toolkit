---
name: to-slices
description: Plan how to split a seed into reviewable PR-sized slices. Scores each slice against the repo's complexity bot, bands it green/yellow/red/blue, and writes docs/slices/<seed-name>.json. Plan stage, then a ticket stage that writes tickets only after one confirm. Use when the user wants to split a seed into stacked PRs or check whether a seed fits in one PR.
model: sonnet
effort: high
invokedBy: human
---

# To Slices

Split a seed into slices that each review well, score them the way the repo's complexity bot would, and write the slices file. Steps 1 to 10 are the plan stage and never write outside the repo. Step 11 is the ticket stage and writes tickets only after one confirm.

## Contract

**Consumes:** seed file, see `contracts/seed-contract.md`
**Produces:** slices file at `docs/slices/<seed-name>.json`, see `contracts/slices-contract.md` (schema_version: `"1"`, producer `to-slices`)

All mechanical steps run scripts under `~/.dotfiles/claude-code-shared/scripts/slices/`. Never re-implement their checks in prose or ad-hoc code. If a script is missing or exits unexpectedly, stop and report its output.

## Process

### 1. Locate and gate the seed

If a path argument was passed, use it. Otherwise list `docs/seeds/*.json` and ask the user to choose. Never auto-pick. Use `command ls` or a glob for listings.

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/slices/check_seed.py <seed-path>
```

- Exit 0: the printed slug names the seed. Continue.
- Exit 2: the seed is a draft. Show the open threads the script printed and stop. Do not ask questions and do not slice.
- Exit 1: show the validator stderr verbatim and stop.

### 2. Load the bot config

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/slices/bot_config.py --repo <repo-root>
```

Save the JSON to the scratchpad. Pass any `warnings[]` on to the user. `prompt_text` and `adapter_text` feed the scorers, `thresholds` feeds the gate.

### 3. Map the seed's scope to real files

Spawn `caveman:cavecrew-investigator` (Haiku) with the seed's summary and decisions. Ask for the real file paths the work touches, whether each exists or is new, and rough sizes in lines. Use its table as the ground truth for `files[]` and line estimates.

### 4. Draft slice specs

The session model drafts a JSON list of slice specs (fields: `id`, `title`, `files`, `est_code_lines`, `est_test_lines`, `change`, `predicted_flags`, `depends_on`, `floor`, `first_wave`, `stack_recommended`). The build rejects other shapes:

```json
{"id": "S1", "title": "Add export table", "change": "Two to four plain sentences.",
 "files": [{"path": "src/export.py", "kind": "new"}],
 "est_code_lines": 60, "est_test_lines": 80, "predicted_flags": [], "depends_on": [],
 "floor": false, "first_wave": true, "stack_recommended": null}
```

`kind` is `new`, `modified` or `test`. `stack_recommended` is `null` or `{"reason": "..."}`.

Shape rules:

- Prefer wide shapes (many independent slices) over long chains.
- Put code with no caller yet first.
- Backend before frontend.
- A feature flag goes in flag-off first, and the flip is its own slice.
- Each slice is complete and passes on its own. If one cannot be, name the broken rule in its `change` text.

Write the specs to a scratchpad file.

### 5. Flag, score, gate

1. Score the slices with the script. It runs one `slice-scorer` per slice with no tools, and sends the bot `prompt_text`, the `adapter_text` and that one slice spec verbatim. Do not spawn the scorer with the Agent tool.

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/slices/run_scorers.py \
  --config <bot-config.json> --specs <specs.json> --results <results.json> [--only S2 S3]
```

2. Then run:

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/slices/score_slices.py \
  --thresholds <bot-config.json> --specs <specs.json> --results <results.json> \
  --gates <gates.json> --scores <scores.json>
```

For each slice it runs `path_flags.py` and `gate.py`, then writes both output files. A non-zero exit is a hard stop.

### 6. Dependencies

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/slices/deps.py <specs.json>
```

Use `first_wave` and `longest_chain` from the output to set each spec's `first_wave`, and surface `chain_warning` in the plan. A cycle or unknown id exits 1: fix the specs and re-run.

### 7. Re-split rounds

While any slice is red, re-split the red slices and repeat steps 5 and 6. Score only the re-split slices by passing their ids to `run_scorers.py --only`. `score_slices.py` keeps the other entries. Run at most 3 rounds. Stop early when the red count did not drop compared with the previous round. Keep what you have and say which slices stay red.

### 8. Verdict and the hard gate

If exactly one slice remains and it is green, the verdict is `one_pr`. Otherwise it is `split`.

Run the slices file build before showing anything:

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/slices/slices_file.py build \
  --seed <seed-path> --verdict <one_pr|split> \
  --specs <specs.json> --scores <scores.json> --gates <gates.json>
```

A non-zero exit is a hard stop. Show the stderr and fix the inputs. Never show the plan table without a successful build.

### 9. Show the plan

- `one_pr`: print the grade (size and review label, score, band) and tell the user this seed fits one PR, so run `/to-tasks <seed-path>`. When the seed has a ticket, continue to step 11 to stamp it. Otherwise print the line from `stamp_line.py render size --band <band> --lines <est_code_lines> --flags <comma-separated predicted_flags>` for the user to paste, and stop.
- `split`: show a table with one row per slice: slice, size and score, est lines, flags (each with its source: path or scorer), band, waits on, and first wave. Below it give the longest chain and any chain warning, plus stack recommendations from `stack_recommended`. Print the slices file path.

### 10. Plain-word edits

The user may ask for changes in plain words (merge two slices, move a file, split one). Apply them to the specs, then re-run steps 5 to 8 for only the changed slices, and re-run `deps.py` for the whole plan. Show the table again.

### 11. Ticket stage (split verdict, or one_pr when the seed has a ticket)

Nothing in this stage writes anywhere before the user says yes in 11.4.

**11.1 Resolve the ticket system.**

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/slices/destination.py
```

It prints `{repo, domain, adapter}` with adapter `linear` or `github-issues`. A non-zero exit names the domain: show it and stop. Do not guess an adapter.

**11.2 Resolve the parent.** The parent is the seed's ticket ID by default. When the seed has none, ask the user to either name an existing parent ticket or let /to-slices draft one in the same preview. Every split needs a parent, so do not offer any other choice. A drafted parent's title is the seed title, and its body is the seed's problem statement (or summary) and success metrics. Nothing is recorded until 11.5. A `one_pr` verdict has no parent: the stamp goes on the source ticket, or is printed when there is no ticket.

**11.3 Preview.** For `one_pr`, preview only the source ticket and the `Size budget:` line, then go to 11.4. No ticket is created and no parent is needed, so skip 11.2.

For `split`, first write each slice's share of the seed's acceptance criteria to `<criteria.json>` in the scratchpad, as `{"S1": ["criterion", ...]}`. Then run:

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/slices/create_pending.py <slices-file> --dry-run \
  --seed <seed-path> --criteria <criteria.json> [--parent <parent-id>]
```

Show every request's full title and body as printed, the target repo (or Linear team), the parent (existing, or the drafted title and body), and the stamp line that will be written. Slice ids in a body become ticket ids when created. Only pending slices are listed, so a re-run previews only the slices with no `ticket_url`.

For `linear`, the team is the named parent's team (read it with the Linear `get_issue` tool). For a drafted parent, ask the user.

**11.4 One confirm.** Ask once: "Create these tickets and stamp the parent? (yes/no)", or for `one_pr` "Stamp <ticket>? (yes/no)". This single confirm covers every outside write in this stage: the drafted parent, all sub-tickets, and the stamp. Do not ask again later. Anything other than yes ends the skill with the slices file untouched by tickets.

**11.5 Write, only after yes.** For `one_pr`, skip to step 3.

1. Record the parent. For a drafted parent, create it first with a `create` request (`parent: null`, `blocked_by: []`) through `tickets-github.sh` or the `slices-ticket-linear` agent. Then, for a named or a newly created parent, run `slices_file.py set-parent <file> --id <ID> --url <URL>`. `drafted` stays false, since the ticket is filed.
2. Create sub-tickets in dependency waves from `deps.py` (its `waves` output), so blockers exist before the tickets they block. Only slices from `slices_file.py pending` are created.
   - `github-issues`: `python3 ~/.dotfiles/claude-code-shared/scripts/slices/create_pending.py <slices-file> --repo <Org/Repo> --seed <seed-path> --criteria <criteria.json> --parent <parent-id>`. It walks the waves, calls `tickets-github.sh`, and writes each URL back with `slices_file.py set-ticket-url`, which re-validates.
   - `linear`: run `create_pending.py <slices-file> --next-wave --team <team> --seed <seed-path> --criteria <criteria.json> --parent <parent-id>`. For each entry in `requests`, spawn the `slices-ticket-linear` agent with its `request` and `team`, then run `slices_file.py set-ticket-url <file> --slice <slice> --url <url>` with the result URL. When the wave is done, run `--next-wave` again. Stop when `requests` is empty.
3. Stamp. For `split`, put `Sliced: ...` on the parent, rendered by `stamp_line.py render sliced --keys <ticket ids>` and written with the adapter's `stamp` op. For `one_pr`, put `Size budget: ...` on the source ticket, rendered by `stamp_line.py render size`. With no ticket, print the line for the user to paste.
4. Re-validate: `slices_file.py validate <file>`.

**11.6 Failures.** A failed `set-ticket-url` or validate leaves the tickets already created. Fix the slices file, then run `slices_file.py set-ticket-url` again for the affected slice. Never re-create tickets: `pending` skips every slice that has a `ticket_url`. An adapter failure stops the run; fix the cause and re-run step 11, which creates only what is still pending.

### 12. Prediction log

After step 11 finishes writing back tickets, record the predictions so they can be compared with real review outcomes later. Each run adds a row for every ticketed slice, so a re-run repeats rows:

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/slices/prediction_log.py append --slices-file <slices-file>
```

It appends one line per slice that has a `ticket_url` to `~/.dotfiles/claude-code-shared/learnings/slice-predictions.jsonl` (ticket id, predicted score, band, flags, est_code_lines, seed, parent and sibling tickets, timestamp). Slices with no ticket are skipped. Run it once per run, after 11.5 step 4. A non-zero exit is reported but does not undo any ticket.

### 13. Kickoff prompts

After step 12 finishes, print one ready-to-paste prompt per created ticket:

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/slices/kickoff.py --slices-file docs/slices/<seed-name>.json
```

Each prompt opens with `/grill-me <ticket id>` and tells the next session that the ticket's acceptance criteria are the scope, the parent was already grilled and split, the size budget applies, Out of scope work belongs to the named siblings, and to move straight to generating a seed. Slices without a `ticket_url` print nothing. Show the output as is.

<!-- learning-capture:start -->
Read and execute `~/.dotfiles/claude-code-shared/resources/learning-capture.md`.
This skill's slug is `to-slices`.
<!-- skill-done: to-slices -->
  - `/to-tasks` — a one-PR seed is ready to turn into tasks
<!-- learning-capture:end -->
