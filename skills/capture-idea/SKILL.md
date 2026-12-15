---
name: capture-idea
description: >
  Capture an idea as a GitHub issue without breaking flow. Each idea is labeled idea or fix.
  Use when the user says any verb plus the word "idea" ("capture idea", "log idea", "file idea",
  "save idea", "note idea"), or "review ideas", "flush ideas", "import ideas", or invokes
  /capture-idea. A bare /capture-idea asks what the idea is. Builds the issue, shows one compact
  plain-text preview, and files it in the background on y.
model: sonnet
effort: low
invokedBy: both
---

# Capture idea

Fast in-session idea capture to GitHub Issues. Eric never names the repo. One preview, one reply,
no popups, no mini grill. All mechanical steps live in
`~/.dotfiles/claude-code-shared/scripts/idea/file-idea.sh` (the driver); this file only
covers the judgment calls.

Terminology: the thing is always an **idea**. Its `label` is `idea` or `fix`. Never call it a
"capture". Any verb works (capture, log, file, save); the noun "idea" is what routes here.

## Blocking rule

The preview is the only blocking step, and it is plain text. Never use AskUserQuestion, here
or anywhere in this skill. Eric answers with one reply: `y`, `edit` (or a change such as
"make it a fix"), `cancel`, `Nnew` (force a new issue instead of commenting on `#N`).

## Flow (all in the foreground until y)

1. **Parse.** `<verb> idea [fix|bug] <text>`: the label word is optional (`bug` means `fix`).
   Without one, pick `idea` (loose, needs thinking) or `fix` (concrete, something is wrong).
   A bare `/capture-idea` with nothing else: ask once, in plain text, what the idea is.
   `review ideas` and `import ideas`: see their sections below.
   `flush ideas`: run `file-idea.sh flush`, print its output, stop.
2. **Choose the target repo by subject.** Toolchain subjects (skills, agents, hooks, scripts,
   claude-code-shared, shell config, cmux, Claude behavior) go to `Eric-Lingren/dotfiles`.
   A clearly project-specific idea proposes that project's repo (for example
   `Eric-Lingren/SpawnedSapien`). Unclear: dotfiles. The target is always shown in the
   preview for confirmation.
3. **Build the idea JSON** in a temp file: `{title, label, sealed, what, why, where, session}`
   per `contracts/idea-issue-schema.json`. `what` is 1-3 lines, `why` is what Eric was
   doing, `where` is repo, branch and relevant file:line, `session` is the session id.
4. **Run the gate:**
   `file-idea.sh prepare <idea.json> --target <org/repo> --source -`
   It validates, resolves labels, runs `wall-check.sh --mode idea`, flushes the outbox
   (it prints a one-line notice if it retried anything) and looks for a duplicate.
   - Exit 0: print its output as the preview, unchanged.
   - Exit 10 (sealed required, corporate source): anonymize the idea, then rerun. No
     client names, file paths, code snippets, ticket IDs, PR links or session footer. Generic
     toolchain terms only (for example "in a large Django/React monorepo, the review watcher
     misses rebases"). Set `sealed: true` with empty `where` and `session`. The preview shows
     the `⚠ sealed (from <repo>)` marker so Eric can inspect the rewrite.
   - Exit 1: blocked, invalid, or the repo is not an idea target. Print the one-line reason
     and stop. Nothing is filed.
5. **Wait for the reply.** `edit` or a change: update the JSON, rerun step 4. `cancel`: stop.

## On y (background)

- New issue (no `≈` match, or `Nnew`): spawn the `export-tasks-github` adapter in the
  background with `{title, description: <rendered body>, org_repo, labels}`. Render the body
  with `scripts/idea/validate-idea.py <idea.json>` and take `labels` from
  `scripts/idea/resolve-labels.sh <org/repo> <label>` (the plan file from step 4 has both).
  Pass its one-line response to `file-idea.sh finish <idea.json> --target <org/repo> <response>`.
- Approved `≈#N` match: run `file-idea.sh file <idea.json> --target <org/repo> --comment N`
  in the background. It posts "seen again: <why>, <date>" on that issue, never across repos.

Either path prints exactly one line: `✓ idea filed #N [label] <url>` or one `ERROR: ...` line.
On failure the driver already enqueued the idea in the outbox and sent a notification.

## Review (`review ideas`)

Shows the pending idea-scan batch again and files what Eric approves. Never AskUserQuestion.

1. Run `scripts/idea/pending.sh expire`, then `pending.sh list`. Print the list as plain text,
   one line per item, then the reply hint:
   ```
   1. [idea] Review watcher misses rebases
   2. [fix] Banner shows stale count (sealed)
   3. [idea] Pick bucket for seen-again
   y all / 1,3 those, drop rest / n drop all / e2 <change> / ?2 show / 2new force new issue
   ```
   Nothing pending: print `nothing pending` and stop.
2. For each item, run `file-idea.sh prepare` on it (`pending.sh show N` gives the body; the
   item file is `$IDEA_PENDING_DIR/<id>.json`). A `≈#N` match is shown on its line. `Nnew`
   forces a new issue.
3. Apply the reply with `scripts/idea/review-apply.sh "<reply>" [--target <org/repo>]
   [--comment <item>=<issue>]...`. It runs the reply grammar via `pending.sh review-reply`,
   files approved items through `file-idea.sh file` (new issue, or a "seen again" comment
   when `--comment` names the approved `≈` match; `Nnew` means omit it), removes filed and
   dropped items, and prints `edit N <change>` or the body for `e`/`?` replies. For `e`, update
   that item's JSON, re-show the list, and wait for the next reply. Unreviewed items stay queued
   (the 14-day expiry applies).
4. Print one `✓ idea filed #N [label] <url>` or `ERROR: ...` line per filed item.

## Import (`import ideas`, one-time)

One-time migration of the Notion scratch pad. Not a permanent subcommand: once Eric says the
dump is done, stop offering it. Nothing is ever deleted from Notion; Eric archives the page.

1. Ask once, in plain text, for the pasted dump.
2. Split it into separate ideas. Label each `idea` or `fix`. Drop duplicates within the dump and
   against open issues (`find-dupes.sh` via `prepare`). Write them as a JSON array of idea
   objects (`contracts/idea-issue-schema.json`). Imported ideas have no session: `where` is
   `Notion scratch pad`, `session` is empty.
3. `scripts/idea/import-batch.sh split <items.json> <out-dir>` writes batches of at most 15.
4. For each batch in order: `import-batch.sh queue <batch.json>`, then show the same compact list
   as Review and take one reply via `review-apply.sh`. Clear the queue (remaining items dropped
   with `n`) before the next batch. Say `batch 2 of 3` between batches.

## Contract

**Format:** idea issue — `contracts/idea-issue-schema.json`
**Role:** producer (builds the idea JSON that `file-idea.sh` files as a GitHub issue)

**Validate the idea JSON** (`file-idea.sh prepare` runs this check itself):
```bash
bash ~/.dotfiles/claude-code-shared/scripts/shared/validate-schema.sh \
  --instance ~/.dotfiles/claude-code-shared/contracts/idea-issue-schema.json <idea.json>
```

<!-- learning-capture:start -->
Read and execute `~/.dotfiles/claude-code-shared/resources/learning-capture.md`.
This skill's slug is `capture-idea`.
<!-- skill-done: capture-idea -->
<!-- learning-capture:end -->
