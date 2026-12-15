---
name: pr-revise
description: >
  Live review of PR feedback over the packet the background pipeline built. One command, no flags.
  If the background work for the PR is finished it goes straight to review, otherwise it runs the
  pipeline first. Walks Ask items then Fix items one at a time, shows the dropped list (pull any back),
  then one final check (combined diff, replies, test results) and a single push-and-post confirmation,
  after which gxpush and relay run. Fires attribution-tracer for confirmed escapes. Use when the user
  says "revise PR", "process PR feedback", "review my PR comments", or invokes /pr-revise.
slug: pr-revise
model: sonnet
effort: high
invokedBy: human
---

<!-- tier-delegate: managed by sync-model-tiers.py -->
## Delegate menial lookups to Haiku (cost control)

During this skill, push pure read-only lookups DOWN to a cheap subagent instead
of running them on the current model. This covers: multi-file grep/glob,
"where is X defined / what calls Y", mapping a directory, reading many files to
locate something, or fetching a URL for reference.

Use the Agent tool with the `caveman:cavecrew-investigator` subagent (Haiku,
returns a compressed file:line answer). If that subagent is unavailable, spawn a
general agent with `model: haiku`. Keep all reasoning, decisions, and edits on
the current model. Delegate only the menial searching.
<!-- /tier-delegate -->

## Scope

This skill reviews feedback on a PR the **user already published**, over the packet that
`pipeline.py` built in the background. It is not for pre-vetting your own code (use
`/pr-code-review`) and not for reviewing someone else's PR.

Nothing leaves the machine until the single final confirmation (Step 7). Before it: no push, no
GitHub comment, no resolved thread. After it: `gxpush` pushes, `relay` posts.

**The interactive part is this file; every mechanical part is a script.** All review state lives
in `~/.dotfiles/claude-code-shared/scripts/pr-revise-watcher/review_session.py` (the `rs` shell
function below, with `--pr N`). It finds the repo from the worktree, so never type or guess one.
Never track answers in your head: each answer is
written to the decision log the moment you run `rs answer`, so closing the session loses nothing
and the next run resumes at the first unanswered item. Do not read or write the decision log,
packet or packet index yourself.

```bash
rs() { python3 ~/.dotfiles/claude-code-shared/scripts/pr-revise-watcher/review_session.py --pr N "$@"; }
```

**Fixes come first.** A reply that promises a change posts only with the commit that made it, so
the reviewer gets the link. `rs` refuses `keep` on such a reply and `final` blocks one that slipped
through. Do not offer to post it now and fix it later.

**What the user sees.** Thinking is not shown to the user and tool output is collapsed, so neither
counts as telling them anything. `next` and `final` return a `display` string with everything the
question needs. Every AskUserQuestion in Steps 4, 6 and 7 puts `display` verbatim **in the
`question` field**: the full `display`, a blank line, then the one-line ask (for example "How to
answer?"). Use **no option previews**. The question field renders in full; the preview box has a
height cap and clips the bottom of the card (the draft reply). Message text printed before the
question is not enough: a turn can hold only thinking and the tool call, which leaves the user a
bare prompt. Never rewrite, shorten or summarize `display`.

## Step 1 — Resolve the PR and repo

Accept a PR URL or number as the argument. With none, run `gh pr list --author @me --state open`
and have the user pick one. Assert the repo with `rs check-repo`
(compares the PR's base repo from gh with the worktree's `origin` remote). On non-zero exit, show its
stderr (both repo names or the lookup failure) and stop.
Work from the PR's own worktree so `rs` can read and revert fix commits (`--worktree DIR`, default cwd).

## Step 2 — Finished packet, or run the pipeline first

```bash
rs status
```

- `"action": "review"`: the background work is finished. Go straight to Step 3. Do **not** re-run the pipeline.
- `"action": "run_pipeline"`: run the printed command (`pipeline.py run --repo Org/Repo --pr N`), then `rs status` again.
  If the run fails or the packet is invalid, show the failure and stop; nothing was marked processed.

The pipeline is the headless orchestrator behind the packet. In order: collect, scope, facts, the
dropped-but-needed check, fact-check and scope answers (`investigator-code`, `pr-revise-scope`, each
with quoted evidence), adversary and judge, rules (`rules.py` is the only source of a comment's pile:
Fix, Ask or Ignore), reply drafts (`reply-drafter`), fixes as local commits (`fixes.py`, skipped while
`auto_fix` is paused), then packet assemble, validate, mark and register as unreviewed. Each step
retries once; a comment-level failure sends only that comment to Ask marked "couldn't verify".

## Step 3 — Overview

Print the `overview` from `status` in a few lines as message text: who commented, what happened in
each round (comment count, Ask/Fix/Ignore split, fixes applied or asked), and every warning (failed
steps, "couldn't verify", `auto_fix` paused). Each `display` repeats the counts and warnings, so a
missed message loses nothing. Rounds are walked in order, lowest first.

## Step 4 — Items, one at a time

```bash
rs next
```

`"stage": "item"` returns exactly one item, Ask items first, then Fix items (rounds ascending inside
each). Ask the user with `display` as the question, then record the answer:

```bash
rs answer <comment-id> <decision> [--reply "edited text"]
```

- **Ask item:** `fix` (make the change, then post the reply with its commit link), `keep` (post the
  draft, for a reply that promises no change) or `drop` (no reply). `fix` waits for build-code, see
  "Fixes without a commit" below.
- **Demoted Fix** (an Ask item with `demoted_fix: true`): the background fixes step could not apply the edit
  (tests failed, no test command, and so on), so **no edit was applied**. Say that first, with the reason from
  `evidence`. Offer three choices: `fix` (apply the edit in this session: it is treated as an approved Fix
  that waits for build-code, see "Paused `auto_fix`" below), `keep` (post the reply) or `drop` (no reply).
  When `failed_fix_commit` is present, the background edit was kept: show it with `git show <sha>`.
  The `fix-tasks` file tells build-code to start from it. After `fix`, the reply is stale until you
  write one that matches (`needs_new_reply: true`): run `rs edit-reply <id> "<text>"` after `fix-done`.
  Never apply anything automatically. Its old draft is stale: `draft_stale: true` and a `stale-draft` entry in
  `reply_violations` mean the text must not be posted. If a fresh Ask-style draft is shown, use that; otherwise
  write one with `rs edit-reply <id> "<text>"` that does not claim a change was made or is being made.
- **Fix item:** `fix` (keep the fix and post the reply), `decline` (revert the fix, no reply) or `drop`.
- There is **no accept-all for Ask items and no keep-the-rest shortcut**. Offer one decision per item.
  `rs` refuses an answer for any item that is not the one `next` returned.
- A Fix item whose `fix_mode` is `committed` shows the commit; show its diff with `git show <commit>`.
- A user decision that differs from Claude's pile is an override. `rs` logs it and writes the learning
  through the single learning writer; do not do that yourself.

**Fixes without a commit.** This covers `fix` on an Ask item, and a Fix item with `fix_mode: "plan"`
(`auto_fix` paused). For a plan, show the **plan first** (`plan.summary`, the comment, file:line).
Code changes happen only after the user approves, and only through build-code, never through the
background fixes step:

1. `rs answer <id> fix` on approval (`needs_build_code: true`). A `decline` makes no change. For an
   answer already logged as `keep`, use `rs switch-to-fix <id>`.
2. When no Fix item is left unanswered, run `rs fix-tasks`. It writes a task file of the approved items.
3. Run `/build-code <task_file>`. It makes the commits and runs the tests.
4. For each task, record the commit: `rs fix-done <comment-id> --sha <commit> --tests "<result>"`.

`final` and `confirm` refuse while an approved fix is still waiting for build-code.

## Step 5 — Diligence gate (investigator)

The pipeline already ran `investigator-code` and `pr-revise-scope` on every claim-bearing comment
(user instructions are exempt, praise is skipped). Do this step live only for an item whose
evidence says "couldn't verify", or when the user disputes an item's evidence. **For each claim**,
spawn the `investigator` agent (Agent tool) with the reviewer's claim text as `claim` and the repo
root as `cwd`. Spawn all of them in one batch, one Agent call per claim, and wait for all results.
Reviewer and bugbot comments are unverified claims; the investigator is what makes the output trustworthy.

| Verdict | Action |
|---------|--------|
| `VERIFIED_TRUE` | **Proceed.** Claim confirmed; the draft stays unchanged. |
| `CONTESTED` | **Proceed.** Genuine disagreement; note the contested status in the reply (`rs edit-reply`). |
| `INSUFFICIENT_EVIDENCE` | **Downgrade.** Caveat the claim explicitly. Never state it as fact; drop the reply if it cannot be written without asserting the unverified claim. |
| `VERIFIED_FALSE` | **Drop.** Exclude the claim from the reply entirely and tell the user the reviewer's stated reason is factually wrong. |

Bulk shortcuts are not offered. If the user still wants a change on a `VERIFIED_FALSE` item, find a
valid independent reason first; if none exists, ask the user for one.

## Step 6 — Dropped list

When `next` returns `"stage": "dropped"`, ask with `display` as the question: it lists every
dropped (Ignore) item with the reason it was dropped. The user may pull any back:

```bash
rs pullback <comment-id> [--as keep|fix]
```

`pullback` writes the decision to the log at once (a pulled-back Ignore item is an override) and
adds the item to the review: its reply goes into the final check, and `--as fix` on an item with no
commit goes through build-code as in Step 4. When the user is done: `rs dropped-done`.

## Step 7 — Final check and the single confirmation

```bash
rs final
```

`display` holds, in this order: the **combined diff** of every kept fix (clipped; show the rest with
`git show` if the user asks), **all replies** as they will be posted (reviewer, thread, body), the
**test results**, and anything in `will_revert` (declined fix commits that come out). `blockers`
must be empty (unanswered items, dropped list not seen, fix waiting for
build-code, a reply that fails the reply-quality rules). Fix reply text with `rs edit-reply <id> "..."`
and run `final` again.

When the user wants a change after seeing this, run `rs switch-to-fix <id>`, do "Fixes without a
commit", then run `final` again.

Then ask **one** question, `display` followed by "Push the branch and post these
replies?" This is the only confirmation. On yes:

```bash
rs confirm
```

`confirm` reverts declined fix commits, marks the packets reviewed (`packet_status.py`; `gxpush`
blocks while a packet is unreviewed), writes `relay-tasks.json` and prints the hand-off. It
pushes and posts nothing itself. On no, change nothing; answers stay logged and `confirm` is never run.

## Step 8 — Hand-off, then attribution

Run the `handoff` steps from `confirm` in order:

1. `gxpush` (the push; the packet is now reviewed so it will not block).
2. `/relay <task_file>` for the replies. The file is pre-approved by Step 7 (see relay's
   "Pre-approved task files"); relay still checks for duplicates, verifies each post and writes each
   reply task's status back. Skip this when the hand-off has no relay step.

Then, in this live session, for each entry of `attribution_candidates` ask the user whether it was a
confirmed escape (a real bug that got past code review). For each one the user confirms, first
resolve the PR's seed with
`~/.dotfiles/claude-code-shared/scripts/attribution/branch-to-seed.py "<branch>"` (the candidate's
`branch`). Exit 0 prints JSON `{"branch", "seed_path", "tasks_path"}`; exit 1 means the branch has no
seed, so omit both paths and spawn anyway. Then spawn one `attribution-tracer` subagent with:
- `issue_description`: the reviewer's exact words (`claim`)
- `pr_url`: from the candidate
- `branch`: the candidate's `branch`
- `seed_path`: from the lookup (omit on exit 1)
- `tasks_path`: from the lookup (omit on exit 1)
- `transcript_path`: the output of `~/.dotfiles/claude-code-shared/scripts/learning/resolve-transcript-path.sh`
  verbatim (an absolute path or `null`; never a placeholder)

One call per confirmed escape, not one per session. Never fire it for a false flag, a
not-an-escape, an unverified claim or a non-bug comment. The record's `fix` may be empty; that is intended.

### 8b. Reply-body quality bar

The deterministic rules live in
`~/.dotfiles/claude-code-shared/scripts/pr-revise-watcher/reply_check.py` (no commit SHA, no reviewer
handle, no meta-commentary, no hedging, no restating the comment, no claim that unwritten work is
done). Do not restate them here; `rs` runs that script on every draft and edit, and a violation blocks
`final`. The judgement rules stay with you when editing a draft: match the reviewer's register, cite
only real paths and lines, reply as the PR author in first person. Resolve the voice through the
`pr-revise` entry of `claude-code-shared/resources/voice-routing.json`, never a hard-coded profile.

---

<!-- learning-capture:start -->
Read and execute `~/.dotfiles/claude-code-shared/resources/learning-capture.md`.
This skill's slug is `pr-revise`.
<!-- skill-done: pr-revise -->
  - `/to-tasks` — the seed is written and ready to break into code + reply tasks
<!-- learning-capture:end -->
