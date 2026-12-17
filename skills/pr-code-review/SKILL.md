---
name: pr-code-review
description: >
  Comprehensive code review of staged changes or a PR. Checks for bugs, security issues,
  performance, and adherence to project conventions. Use when user says "review my changes",
  "review this PR", "code review", or invokes /review.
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

## Contract

**Format:** task file — `contracts/task-schema.json` (schema_version: `"2"`)
**Role:** always produces a task file with `review_finding` entries after the investigator gate (Step 5)

**Caller-context output modes:**
- `sprout-seed` caller: auto-select `fix` mode (the task file feeds to `build-code`)
- args contain `--fix` or `--comment`: preselect that mode (`--comment` still runs the pick, preview, and approval gate)
- standalone invocation with no flag: review first, then offer actions in Step 6

Every mode produces the same task file. The mode only decides what happens after.

### Headless mode (review-watcher worker)

Entered when args contain `--headless <run-dir>` or the environment has `REVIEW_WORKER=1` (the run directory is then the one named in the prompt). Used by `scripts/review-watcher/run-review.sh`. The worker is read-only: it never posts, never asks, never hands off.

In headless mode:
- Never call `AskUserQuestion`. Never run Step 5 (no task file, no `next-task-id.sh`, no `docs/tasks/` write) and never run Step 6 or the new-session handoff block.
- Never run `post-pr-review.py`, `gh pr review`, `gh pr comment`, `gh api` writes, or any other command that writes to GitHub. `post-pr-review.py` refuses under `REVIEW_WORKER=1`.
- Steps 1 to 4 run unchanged (diff, dimension agents, line validation, dedup, investigator gate).
- Spawn all five dimension agents on every run. A small, deletion-only or obviously fine diff is not an exemption, and reading the diff yourself never replaces them. The runner fails a run whose `modelUsage` shows only the session model.
- After the investigator gate, write exactly two files, only inside `<run-dir>` (Write to `<run-dir>` is the only permitted write):
  - `<run-dir>/findings.json`: a JSON array of `{"file", "line", "body"}` objects, the input shape of `scripts/egress/post-pr-review.py`. `body` is the full comment text in the Step 1a voice. Use `[]` for a zero-finding review.
  - `<run-dir>/summary.md`: the Output format findings block (emoji summary line, per-file findings, Verdict). Follow it with one `Steps executed:` line that lists each step that ran and names any step that was skipped, so a skipped step is visible. For example: `Steps executed: 1, 1c, 1b, 1d, 2 (5/5 dimension agents), 2a, 3, 4 (N investigator spawns)`. Report the dimension agent count and investigator spawn count as they actually happened, not as planned.
- Then stop. Print one line, `headless review complete`, and nothing else. The runner records the session id and posts nothing.

---

You are performing a thorough code review. Follow this process exactly.

Do not ask the user anything before the review. Start at Step 1.

## Step 1: Gather the diff

First, identify the current branch and find its associated PR:

Run `gh` and `git` commands, including `gh pr diff`, from the repo working directory. Do not `cd` into the scratchpad or any other non-repo directory first. Outside a git repo, `gh` cannot resolve the repository and the call fails. To save output to the scratchpad, stay in the repo and redirect to the absolute scratchpad path, e.g. `gh pr diff <number> > <absolute scratchpad path>/pr.diff`. A relative path would resolve against the repo and write the file into the worktree. After saving a diff to a file, run `test -s <absolute path>` to confirm it is non-empty before you use it. An empty file usually means the capture failed, for example because the command ran outside the repo. Do not review an empty diff as if the PR had no changes. Check the command's stderr and the working directory, then re-run the capture. If it is still empty, stop and tell the user.


```
git branch --show-current
```

Resolve the repository once, from the repo working directory:
```
gh repo view --json nameWithOwner -q .nameWithOwner
```
Pass the result as `--repo <owner>/<repo>` on every diff fetch. With an explicit repo, the fetch does not depend on the shell's current directory. If the user named a PR in a different repository, pass that repository instead.

If a PR number was explicitly provided, use it directly:
```
gh pr diff <number> --repo <owner>/<repo>
```

Otherwise, look up the PR for the current branch:
```
gh pr view --json number,url 2>/dev/null
```

If a PR exists, fetch its diff:
```
gh pr diff <number> --repo <owner>/<repo>
```

If the diff fetch fails with HTTP 406, the PR's diff is too large for the API to return. This applies whether the PR number was given or looked up. Do not improvise another approach. Fall back to a local merge-base diff of the PR head against the PR's base branch:
```
BASE=$(gh pr view <number> --repo <owner>/<repo> --json baseRefName -q .baseRefName)
HEAD_SHA=$(gh pr view <number> --repo <owner>/<repo> --json headRefOid -q .headRefOid)
git fetch origin "$BASE" "$HEAD_SHA"
git diff $(git merge-base "origin/$BASE" "$HEAD_SHA").."$HEAD_SHA"
```
Use `git diff --name-only` on the same range wherever a later step asks for `gh pr diff --name-only`. The PR still exists, so every later step that needs a PR (sidebar link, Step 1c threads, the Step 4 SHA pre-check, comment posting) runs as normal. Tell the user the diff came from the local fallback. If the fetch fails or the diff is empty, stop and tell the user.

Once the PR number is known (explicit or found), put its link in the cmux sidebar so the user can open the PR before any comment is drafted. Get the URL with `gh pr view <number> --json url -q .url` if you don't have it yet, then run:
```
CMUX_REPORT_PR_RESEND= python3 ~/.dotfiles/claude-code-shared/scripts/review-watcher/report-pr.py <number> <url>
```
The empty `CMUX_REPORT_PR_RESEND=` makes it send once and return at once. By now the pane's first-prompt clear has passed, so no resends are needed, and the call must not block. It is a silent no-op outside cmux and never fails. Skip it in headless mode.

If no PR exists (local-only branch with no upstream PR), fall back to diffing against the merge base with the main branch:
```
git diff $(git merge-base HEAD origin/main)..HEAD
```

Read CLAUDE.md if present — it defines the project's conventions you must enforce.

## Step 1c: Load existing review threads

When a PR exists, fetch its existing inline review comments before spawning dimension agents. This matters most on a re-review. Skip this step when Step 1 fell back to the local merge-base diff.

```
gh api repos/{owner}/{repo}/pulls/<number>/comments --paginate
```

Group the comments into threads by `in_reply_to_id`. For each thread, keep the `path`, `line` (or `original_line` when `line` is null), the root comment body, and whether a reply from someone other than the root author exists (the thread was answered). An empty result means this is a first review. This call is a read-only GET, so it also runs in headless mode. Keep the thread list for deduping agent findings later in the review.

From these threads, list the changes reviewers asked for, such as an assertion to add, a check to keep, or a pattern to follow. Give each one with its `path`, line, and a short quote of the request. In Step 2, pass this list to every dimension agent along with the diff and CLAUDE.md, as constraints. An agent should not suggest removing, weakening, or reverting a change a reviewer asked for. If the agent thinks a requested change causes a real problem, it raises a `q` that names the thread, not a `bug` or `risk` that undoes the change. If there are no requested changes, or this step was skipped, say so in each agent's prompt.

## Step 1a: Resolve voice profile

Before drafting review comments, resolve this skill's voice profile: look up `pr-code-review` in `claude-code-shared/resources/voice-routing.json`'s `skills` map to get the mapped profile name(s), then resolve each name in the `profiles` map to its `file` path (relative to `claude-code-shared/resources/voice-profiles/`) and read that file. Write review comments in that voice. Do not hardcode a profile filename — always resolve it through `voice-routing.json` at run time.

If the resolved profile has a `Comment phrasing` section (for example, `resources/voice-profiles/dev-office.md` has one), follow it for every comment. Put the evidence first. Then phrase the suggestion or ask as a question, such as "should we", "can we", or "want to do this here or in a follow-up?". Hedge only the ask, never the factual claim. Its before/after pairs set the quality bar for each drafted comment.

## Step 1b: Derive accurate line numbers from the diff

**Never cite a line number from the raw diff file's row count.** That number is meaningless to a reader navigating the source file.

Every hunk in a unified diff starts with a header:
```
@@ -old_start,old_count +new_start,new_count @@
```

`new_start` is the first line number in the **new file** for that hunk. Walk each line after the header and maintain a running counter:

- Line starts with ` ` (context): this line exists in the new file at the current counter. Increment counter.
- Line starts with `+` (added): this line exists in the new file at the current counter. **This is the line number to cite for added code.** Increment counter.
- Line starts with `-` (removed): this line does **not** exist in the new file. Do **not** increment counter.
- A new `@@ ... @@` header: reset counter to the new `new_start` value.

When you form a finding, cite the **new-file line number** derived this way, not the diff row.

The dimension agents never see this step. They get only the diff, CLAUDE.md, and their dimension prompt. When you spawn them in Step 2, add this rule to every agent's prompt, including dimensions whose prompt does not already state it: set `line` to the new-file line from this hunk walk, never the row count within the diff text. Also tell each agent to confirm every cited line with a fresh read of the new file just before returning its findings. Use the Read tool, or `git show <sha>:<path>` when the local worktree is not at the PR head. Cite the line number that read shows, not one recalled from the diff or from an earlier read. If the agent cannot read the file, it keeps the hunk-walk value and Step 2a checks it.
If the changed line is a removal (a `-` line) with no replacement, cite the nearest surrounding context line in the new file instead, and note it was removed.

## Step 1d: Detect diff languages

Before spawning dimension agents, list the changed file paths. Use `gh pr diff <number> --name-only`, or `git diff --name-only $(git merge-base HEAD origin/main)..HEAD` on the local fallback. Map each path to a language by extension (e.g. `.ts`, `.tsx`, `.js`, `.jsx` → TypeScript/JavaScript; `.py` → Python). Ignore docs, lockfiles, and config files when deciding. Record the resulting language set.

In Step 2, pass the language set to every agent. The conventions and test-coverage prompts below are written for TypeScript/React. When the diff has no TypeScript or JavaScript files, tell those two agents to skip the TypeScript/React, design-system, and frontend test-tooling items. They should apply the project's documented conventions and test framework for the detected languages instead (from CLAUDE.md and the repo's lint and test config). For a mixed diff, apply each checklist only to files in its language.

For Python files, give the conventions agent this baseline in place of the TypeScript/React list. Use it unless CLAUDE.md or the repo's lint config says something stricter: snake_case functions and variables, PascalCase classes, UPPER_SNAKE_CASE constants, type hints on new public functions, no bare `except:`, no mutable default arguments, and no unused imports. Treat the repo's configured linter or formatter (e.g. ruff, flake8, black) as the source of truth for style. Give the test-coverage agent the project's Python test runner (usually pytest) in place of the frontend tooling. Its checks are fixtures over shared module state, mocks patched where the code under test imports the name, and the same happy-path, error-path, and edge-case coverage.

Shell files are `.sh`, `.bash`, and `.zsh` files, plus extensionless files with a `sh`, `bash`, or `zsh` shebang. For these, give the conventions agent this baseline in place of the TypeScript/React list. Use it unless CLAUDE.md or the repo's lint config says something stricter. Executable scripts have a shebang that matches the syntax they use. Bash scripts set `set -euo pipefail` or the repo's documented equivalent. Skip that check for files meant to be sourced into an interactive shell, since `set -e` there can kill the user's shell. Variable expansions and command substitutions are quoted unless word splitting is intended. Use `$(...)`, not backticks. Use `[[ ]]` in bash and zsh. Function variables are declared `local`. Locals use lowercase names, and exported or environment constants use UPPER_SNAKE_CASE. Do not parse `ls` output. Error messages go to stderr. Flag bash-only syntax in files run by `sh`, and zsh-only behavior (1-based arrays, no word splitting on unquoted expansions) in files that bash also sources. Treat the repo's configured shellcheck or shfmt as the source of truth for style. Give the test-coverage agent the repo's shell test runner in place of the frontend tooling. That may be bats, shellspec, shunit2, or the repo's own test scripts. If the repo has no shell test harness, the agent should not demand one. It flags untested new behavior as `q`, not `risk`. Its checks are as follows. Tests run the script as a subprocess with controlled arguments, environment variables, and a temp working directory. External commands are stubbed with PATH shims or function overrides, not by editing the script under test. Assertions cover exit codes, stdout, and stderr. Happy-path, error-path (missing arguments, failing commands), and edge-case (paths with spaces, empty input) coverage is present.

Backend code often lives in a subdirectory with its own CLAUDE.md. For each changed backend file, also read the nearest CLAUDE.md above it in the tree. Pass it to the conventions and test-coverage agents along with the root one. Where the two conflict for those files, the nearer one usually wins.

When the diff touches a Django project (look for `manage.py`, a settings module, or a `django` dependency), add these Django checks to the Python baseline. Model field changes should come with a migration. Querysets read in a loop should use `select_related` or `prefetch_related`. SQL should go through the ORM or query parameters, not string formatting. New views should have permission checks. For pytest-django tests, the test-coverage agent checks three things. Tests that hit the database use the `db` mark or fixture. Tests use the project's factories or fixtures where they exist, not hand-built rows. Settings changes use the `settings` fixture or `override_settings`, not direct mutation. The project's own CLAUDE.md and lint config override these defaults.

## Step 2: Spawn dimension agents in parallel

Spawn all five dimension agents in a **single parallel batch** — one Agent tool call per dimension, all sent in the same message. Do not wait for any agent to finish before launching the next. Pass each agent: (a) the full diff text from Step 1, (b) the CLAUDE.md content if present, and (c) the dimension-specific prompt below. No diff is too small for this step. Every dimension gets the same full diff, verbatim. Never give a dimension a hand-written summary, an excerpt, or only the files you think are relevant to it. A dimension that sees a partial view misses findings and invents false ones. If the diff is too large to pass in full, tell the user instead of summarizing it.

Spawn each dimension agent with the model named in its heading below, for example `(model: sonnet)` or `(model: haiku)`. Set that model on the Agent tool call. Do not swap in a generic reviewer subagent, such as `caveman:cavecrew-reviewer`, or any other model tier for a dimension. The dimension prompts below are written for their named tier. If the named model cannot be used, tell the user which dimension ran on which model.

### Finding format (all dimensions)

Each agent must return findings as a JSON array. Each element:

```json
{
  "file": "path/to/file.ts",
  "line": 42,
  "severity": "bug|risk|nit|q",
  "category": "correctness|security|performance|conventions|test-coverage",
  "description": "One-sentence problem statement.",
  "suggested_fix": "One-sentence recommended fix.",
  "context": "Optional: a brief code snippet anchoring the finding. Omit this key entirely if not useful."
}
```

Positive observations (praise) use `severity: "praise"`. Line 0 means file-level.

Each agent sets `category` to its own dimension on every finding. Report only issues within your dimension's review scope. If you notice a problem that belongs to another dimension, leave it out. That dimension's agent covers it, and Step 3 dedup merges overlaps by location, not by category.

Some praise rests on assumed framework or runtime behavior that the diff and the code you read do not show, such as transaction rollback, atomicity on error, or middleware that runs before the handler. Mark that praise as unverified. Start its `description` with `Unverified assumption:` and name the behavior it depends on. If the assumption is wrong, the praised code may hide the PR's most serious bug. Praise backed by code you read directly does not need the marker.

`line` is a new-file line number that falls inside a diff hunk. Count it from the hunk header's `new_start` and skip `-` lines. Do not use the row count within the diff text. For a removed line with no replacement, cite the nearest context line in the new file. For a deliberate anchor outside every hunk, see Step 2a item 6.

### Diff-scope rule (all dimensions)

Findings must anchor to a line added or modified in the diff. You may flag a pre-existing issue only if a diff change makes it newly reachable, newly dangerous, or changes its semantics. Before claiming a pre-existing issue is newly reachable or newly exposed, check the base branch and confirm it did not already have the same exposure. If the base already had it, drop the finding. Do not comment on unchanged code that was already present and unaffected by this PR.

This base comparison also applies to `nit` findings on added or modified lines. A line can appear in the diff while its behavior stays the same as on the base branch. Before you raise a nit, read the base version of that code. If the old code already had the same behavior, such as the same unordered query result or the same style, the nit is not a regression, so drop it. Raise it only when the diff introduced the behavior or made it worse.

A candidate nit must pass two checks to stay in the review. The first is this base check: the diff introduced the behavior or made it worse. The second is a convention check: the surrounding file follows the convention the nit claims, or a documented rule or the configured linter requires it (see the conventions dimension's same-file precedent rule). Drop a nit that fails either check. Do not downgrade it to `q` instead. The `q` fallback in the conventions dimension is for a concern that may matter beyond style, not for a style nit with no precedent or regression behind it.

Refactor PRs: code that the diff only moves or extracts counts as pre-existing, even though it shows up as added lines. For example, it may move into a new file, function, or module. Treat moved code as out of scope unless its behavior changed. Compare it with its original location on the base branch. Behavior has changed when the moved code runs in a different order, takes different arguments, gains new callers, or runs in a new surrounding context, such as a transaction or error handler. If only its location or name changed, handle any issue in it as a pre-existing issue under the rule above.

Read surrounding context to understand the change, but the context is for comprehension, not for generating findings.

### Style-reversal check (all dimensions)

Before you suggest a style change that would reverse a pattern the PR applies on purpose, read the PR description with `gh pr view <number> --json body -q .body`. Examples include swapping the setter or helper style the PR uses for another, or undoing a rename the PR makes throughout. If the description states that pattern as the intended convention, drop the finding. The PR may be part of a series. That is the case when its description links related PRs, or when its base branch is not the default branch (check `gh pr view <number> --json baseRefName`). If so, read the series convention before suggesting the reversal. Read the description of each linked or base PR the same way, and check how earlier PRs in the series applied the pattern. If the series sets the pattern as its convention, drop the finding. If the description and the series are both silent, you may still raise it as a `nit` or `q`. Skip this check when no PR exists (local merge-base fallback).

Declared intent applies to every finding, not only style reversals. When a PR exists, read the description once before Step 2. Pass its declared intent to every dimension agent, along with the diff and CLAUDE.md. That intent covers the stated goal, any explicit requirements, and any decision the description names as intentional, such as a constraint the PR keeps on purpose or a behavior it leaves unchanged. Quote these from the description. Do not turn them into new requirements. Each agent drops a finding whose only complaint is a decision the description documents as intentional. It still raises a finding when that decision breaks something the description does not account for. It uses `q` when it cannot tell. If the description is empty or states no intent, say so in each agent's prompt. Skip this when no PR exists.

### API-bound pre-screen (all dimensions)

Before flagging an API-contract concern, confirm the code path reaches the server. This covers renumbering, schema changes, and contract mismatches. Trace the value from the changed line to a network call or serializer. If it stays client-side (e.g. FE-only input filtering or display state), drop the finding. Do not send it to the investigator gate.

### Symbol reuse check (all dimensions)

Before a finding or its `suggested_fix` tells the author to reuse an existing symbol, find where that symbol is declared. This covers constants, functions, types, and helpers. Read the declaration, or grep for it, and check its scope. A symbol declared inside a function, block, or class body cannot be reused from outside that scope. Confirm that the code which would reuse it can reach it from where it is declared. When that code is in a different module, also confirm that the symbol is exported, either directly or through the module path the code would import from. If the code cannot reach the symbol, or the symbol is not exported, suggest moving or exporting it as part of the fix, or drop the reuse suggestion. If you cannot find the declaration, do not suggest the reuse. Raise the duplication as a `q` instead, and name the symbol you could not locate.

### Library call semantics (all dimensions)

Before a finding or its `suggested_fix` relies on how a library or framework call behaves, read that behavior instead of assuming it. This covers what the call returns, the order in which it runs callbacks or handlers, and how one option overrides or merges with another. Read the library's type definitions, its source in the installed dependencies, or its official docs. Do not infer the behavior from the call's name or from a similar library. This also covers framework side effects and the order they run in, such as ORM on-delete actions (set-null, cascade), signals, or hooks that fire before or after a save or delete. Check these before you claim a behavior regression or an ordering problem. When a finding makes such a claim, cite the semantics you read in its `description`. Name the source file, type definition, or doc and the behavior it shows. If you cannot read it, use `q` instead of `bug` or `risk`, and name the call and the behavior you would need to confirm. The investigator gate is the backstop for this check, not a replacement for it.

---

### Dimension: correctness (model: sonnet)

You are performing the correctness dimension of a parallel code review. Return only a JSON array of findings — no prose, no markdown, just the raw array.

Line numbers: set each finding's `line` to the new-file line number from the Step 1b hunk walk. Never use the row count within the diff text. Count from the hunk header's `new_start`, and skip `-` lines.

Review scope:
- Read the files surrounding each changed section for context. A line that looks wrong in isolation may be correct in context. A line that looks fine may conflict with a neighboring invariant.
- **Design holistically:** overall approach, user impact, complexity (unnecessary indirection/over-abstraction/premature generalization), YAGNI (speculative features → nit), parallel safety (race conditions, missing awaits, stale closures), naming clarity, comment quality (why not what).
- **Fowler code smells:** Mysterious Name, Duplicated Code, Feature Envy, Data Clumps, Primitive Obsession, Repeated Switches, Shotgun Surgery, Divergent Change, Speculative Generality, Message Chains, Middle Man, Refused Bequest. Documented project conventions override the baseline. Each smell is a judgement call — label as "possible X". Most map to nit; raise to risk only when fragile.
- **Severity labels:** `bug` (broken behavior), `risk` (works today but fragile), `nit` (style/naming/minor), `q` (genuine question — unsure if a problem).
- **Runtime-dependent claims:** If a claim depends on runtime behavior not evidenced in the diff (lazy evaluation, DOM state, event propagation), use `q` instead of `bug` or `risk`. State what you would need to confirm it.
- **Apparent syntax errors in diffs:** If a hunk seems to show an unclosed JSX tag or a missing bracket, read the actual source file with the Read tool before reporting it. Diff text can carry HTML-encoded entities (e.g. `&lt;`, `&gt;`) that make valid syntax look broken. Report only what the source file confirms.
- **Null dereferences:** Before raising a null or undefined dereference as `bug` or `risk`, trace the full guard path to the access. Check short-circuit operators (`&&`, `||`, `??`), optional chaining (`?.`), ternaries, and earlier returns or throws on the same path. If a guard provably keeps the access from running on a null value, drop the finding. If you cannot tell whether a guard covers it, use `q`.
- **Loading races:** Before flagging a tab flash or loading race in a sub-component, trace the parent render path. Check for a page-level guard (Suspense boundary, `isLoading` gate, redirect) that keeps the component from rendering before data arrives. If one exists, drop the finding.
- **Deferred behavior:** Before you raise a finding about missing behavior, look in `docs/seeds/` for a seed file that matches the PR's feature branch, for example by the branch name or the feature the PR builds. If one matches, first read its `deferred` section, its `out_of_scope` section if it has one, and its `decisions` section if it has one. They tell you which behavior the author left out on purpose, placed outside this PR, or chose as a design decision. If the seed explicitly lists the missing behavior as deferred or out of scope, drop the finding. Behavior the seed defers marks the edge of this PR's scope. Its absence is not a bug. Still raise a finding when code this PR adds or changes breaks something, even if the broken code sits near deferred work. If no seed clearly matches the branch, skip this check.
- **Sibling state surfaces:** When the diff adds a user-facing signal triggered by a state, check the other surfaces that report that same state. Signals include a notification, banner, or alert, and surfaces include an indicator, badge, count, or filter. A diff that widens which states fire one signal can leave the others behind. Grep for other code that reads the same state field or lists the same set of state values. Flag a surface that still lists only the old states, so it shows nothing when the new signal fires. Use `risk` when the gap is visible to users. Use `q` when you cannot tell whether that surface should cover the new state.
- **Hidden form fields:** When the diff hides a form field based on a condition, such as a type or mode selection, or widens the set of values that hide it, check the transition that hides the field. Does that code path also reset the field's form state? If it does not, a value typed before the field was hidden can still be submitted. Before you flag it, read the submit path. If the submit path already drops or ignores the hidden field's value for that condition, drop the finding. Do the same if the backend rejects the value. If the value is kept on purpose so it comes back when the field is shown again, and the submit path filters it out, drop the finding too. A diff that adds a new hiding condition creates a new path to submit the stale value, even when older conditions already had the gap. Use `risk` when the stale value reaches the submitted payload. Use `q` when you cannot tell how the server handles it.
- **Duplicate keys in batch input:** When the diff adds or changes a validator that accepts a list of keyed items, check whether it rejects a list where the same key appears more than once. A keyed item is a cell, row, or entry identified by a tuple of fields, such as an owner ID plus a date. A validator that only checks each item on its own lets duplicates through. A downstream unique constraint then turns them into a server error (500) instead of a per-item validation error (400). Before you flag it, check whether the code deduplicates or merges repeated keys on purpose later, or whether the caller cannot send duplicates. If so, drop the finding. Use `risk` when a unique constraint or overwrite would follow. Use `q` when you cannot tell how duplicates are handled downstream.
- **Draft commits during pending writes:** When the diff adds or changes UI commit logic that compares a local draft to server or cache state to decide whether to save, check whether writes can still be pending at that moment. Examples are a queued mutation or an optimistic update that has not run yet. Cache state can lag behind the last value the user submitted. A revert to an earlier value can then match the stale cache and be dropped. The comparison should use the last submitted value instead. Before you flag it, read the mutation config and the library's write ordering. If writes cannot overlap, or the cache updates before the next commit can run, drop the finding. Use `risk` when a pending write and a stale comparison are both visible. Use `q` when you cannot tell whether writes can overlap.
- **Edits discarded in read-only modes:** When the diff adds or changes an input that can render in a read-only mode, such as a preview, view-only, or locked state, check how that mode blocks edits. The input should be disabled or read-only, so the user cannot make a change. Flag code that still accepts edits in that mode and then silently drops them when they would be committed, for example on close, blur, or save. The user sees a change that never persists. Before you flag it, check whether the mode tells the user that edits will not be saved, or whether keeping local edits is the intended behavior of that mode. If either is true, drop the finding. Use `risk` when the input accepts edits and the commit path visibly discards them. Use `q` when you cannot tell whether the mode is meant to allow local edits.
- **Per-row delete hooks on bulk deletes:** When the diff adds or changes a bulk delete, such as a queryset or batch delete, check whether the deleted rows have a post-delete hook or signal receiver that triggers a sync or other side effect on their parent record. Such a hook usually fires once per deleted row, so deleting N rows of one parent can run that parent's sync N times. The code should collect the affected parent ids for the deleted rows, so the sync can run once per distinct parent and not once per row. Check the sibling bulk write paths in the same code, such as a bulk upsert or update. If they already sync once per parent, the delete path should do the same, and the finding should cite that sibling as the pattern to follow. Before you flag it, read the hook and confirm that it fires on this delete path. Some delete paths skip signals, and the hook may already guard against repeat runs. If either is true, drop the finding. Use `risk` when the per-row hook and a repeated parent sync are both visible. Use `q` when you cannot tell whether the hook fires for this delete.
- **Bulk paths that mirror single-item paths:** When the diff adds a bulk or batch write path that mirrors an existing single-item path, check each branch of the new path, such as create, update, and clear. The same function may already handle a mismatch case in one branch. An example is an owning record that points at a different target row than the one the write looks up or upserts. Confirm that every other branch handles that case too. For example, a clear should act on the row the owning record actually points to, not only on the row the write just upserted. Do not treat the legacy single-item path as proof that a branch is correct. The new code may have copied a gap from it. Before you flag it, confirm the mismatch can occur, for example after a rename or re-keying that leaves the owner pointing at an older row. If it cannot occur, drop the finding. Use `risk` when one branch skips a mismatch case that another branch handles. Use `q` when you cannot tell whether the mismatch can occur. If the legacy path has the same gap, say so in the finding.
- Acknowledge genuinely praiseworthy code with `severity: "praise"`.
- Tone: ask open-ended questions before strong statements; offer alternatives; assume you may be missing context; reserve `bug` for things you are confident are broken.

---

### Dimension: security (model: sonnet)

You are performing the security dimension of a parallel code review. Return only a JSON array of findings — no prose, no markdown, just the raw array.

Review scope — run against **every changed file**:

**Injection & input validation**
- No user input concatenated into SQL, shell commands, or HTML
- All external data validated server-side with allowlists
- Data encoded for target context (HTML entities, parameterized SQL)
- No `dangerouslySetInnerHTML` without explicit sanitization

**Authentication & session management**
- Sessions created server-side with strong random identifiers
- Sessions fully invalidated on logout (not just cleared client-side)
- No auth state in client-controllable locations

**Access control**
- Authorization checks on every request using server-side session state
- No reliance on client-supplied roles/flags/IDs to gate access
- Sensitive operations don't assume caller is authorized just because they reached the endpoint

**Cryptography**
- No hardcoded secrets, tokens, or credentials in source
- No weak algorithms (MD5, SHA1, DES) for security purposes
- Key material not logged, exposed in errors, or stored in plaintext

**Error handling**
- Errors fail closed (deny by default)
- No stack traces/internal paths/system details in client responses
- Sensitive data not in log lines (passwords, tokens, PII)

**Supply chain**
- New third-party dependencies from maintained, reputable sources
- No packages with known CVEs
- Dependency version ranges not dangerously wide (`*` or `>=0.0.0`)

Use severity `bug` for confirmed vulnerabilities, `risk` for likely-exploitable patterns, `nit` for hygiene issues, `q` when uncertain.

Credential leaks: before you flag an axios or fetch call as a credential leak, check the client config and the URL. Cross-origin cookies are sent only when the axios instance sets `withCredentials: true` (or fetch uses `credentials: 'include'`). Confirm whether the URL is a relative path or an absolute presigned URL (e.g. S3), which carries its own auth and is not a cookie leak.

---

### Dimension: performance (model: haiku)

You are performing the performance dimension of a parallel code review. Return only a JSON array of findings — no prose, no markdown, just the raw array.

Review scope:
- N+1 query patterns or loops that hit a database/network per iteration
- Missing memoization on expensive pure computations called in render hot paths
- Unnecessary re-renders (unstable references passed as props/deps)
- Large synchronous operations blocking the event loop
- Unbounded data structures (arrays/maps that grow without eviction)
- Missing pagination/streaming on large result sets
- Inefficient data-structure choices (linear scan where a set/map is warranted)

Only flag real performance risks — not micro-optimizations. Use `risk` for patterns that will cause problems at scale, `nit` for minor inefficiencies, `q` when uncertain.

Fix feasibility: before you rate a finding `risk`, check that the pattern does real harm in its runtime context. For example, a loop that runs only during a short user action costs far less than one that runs all the time. Also confirm that the suggested mitigation works in that context. For example, caching does not help when the value changes every frame, such as a layout measurement inside a scrolling or virtualized view. If the fix is not practical, or the cost is small in context, use `nit` or `q` instead of `risk`.

Pre-existing memoization: before you flag a missing memo, `useMemo`, `useCallback`, or an unstable reference, check the base version of the code. If the same computation or reference was already unmemoized before the PR, drop the finding. Raise it only when the diff makes it worse, for example by moving it into a hot path, adding a consumer that depends on its identity, or making the computation more expensive.

Exclusion: setState in the render body can be the documented React derived-state pattern. It is intentional when guarded by a changed-value check (e.g., `if (next !== prev) setState(next)`). Do not flag it as a performance issue unless you confirm it is not an intentional derived-state update.

Instance count: before you flag a recursive or polling loop as a scale risk from "N concurrent instances," read the component's call sites. Confirm how many instances can be mounted at once. Do not assume the worst-case N.

Callback identity: before you flag a missing `useCallback` on a callback passed to a third-party library, check how that library stores it. Search its source or `.d.ts` for internal ref or `useEvent`-style wrapping. If the library already stabilizes callback identity, do not raise the finding.

React context callback identity: when a context hook wraps some action callbacks in `useCallback` but not others, flag the inconsistency as `risk`. One unwrapped callback in an otherwise-memoized context value creates a new reference on every render and invalidates all consumers. If none use `useCallback`, flag as `q` — the context value may not be memoized at all, which is a separate issue.

---

### Dimension: conventions (model: haiku)

You are performing the conventions dimension of a parallel code review. Return only a JSON array of findings — no prose, no markdown, just the raw array.

Review scope:

**TypeScript / React**
- No `@ts-ignore` or `@ts-expect-error`
- No unconstrained `any` — prefer `unknown` + type guard
- No default exports — named exports only
- No class components — functional only
- No `==` equality — use `===`
- No `~~` floor trick — use `Math.floor()`
- No `+value` coercion — use `Number(value)` or `parseInt`
- Multi-arg functions that could take a single options object — flag as nit
- Booleans that represent more than two states — suggest enum

**Style / formatting**
- Single quotes, no semicolons, trailing commas, 2-space indent
- camelCase variables/functions, PascalCase components/types, kebab-case files, SCREAMING_SNAKE_CASE constants
- No single-letter variable names (including loop counters and callback params); flag every occurrence
- No magic numbers — named constants instead

**Comments**
- No comments that restate what the code does — well-named identifiers already say that
- No comments referencing the current task, ticket, or caller ("added for X", "used by Y", "handles the case from issue #123") — those belong in the PR description and rot as the codebase evolves
- Only comment when the WHY is non-obvious: a hidden constraint, a subtle invariant, a workaround for a specific bug, behavior that would surprise a reader
- Flag TODO/FIXME/HACK comments that lack a ticket reference — they rot without accountability

**Design system (frontend only)**
- Spacing uses `theme.space()` — not raw `px`/`rem` numbers
- Non-spacing lengths use `theme.unit()` — not raw numbers
- No inline Styled Components — use existing DS primitives or `shadcn`
- New UI checks `/src/design-system` before inventing a component
- New domain-aware UI checks `/src/shared-ui` before writing one-off

**Frontend-only scope:** The **TypeScript / React** block above is frontend-only, like this design-system block. In the test-coverage dimension, the render-helper, Testing Library, and MSW items are frontend-only too. Apply these items only to TypeScript/JavaScript files in the diff (see Step 1d). The **Comments** rules are generic and apply to every language. Style and naming follow the project's documented conventions for each language.

Imports: before you flag an import as non-standard, read the imported module. This covers a project-local module used where the library is expected, or one import path chosen over another. Check its docstring or header comment first. If the module documents itself as the project's intended wrapper or entry point, drop the finding. If the module has no docstring or header comment, check CLAUDE.md and other call sites before raising it, and use `q` when the intent stays unclear.

Same-file precedent: when a finding says code breaks a convention that is not written in CLAUDE.md or the lint config, cite a line in the same file that follows that convention. Put the line number in the description, e.g. `(precedent: L12)`. Do not judge the code against a pattern from a different file. Other files may follow a different local convention. If the file has no such precedent, for example because it is new, cite the documented rule instead. If you can cite neither a same-file precedent nor a documented rule, drop the finding or use `q`.

Repo-wide count: before you report a style nit that rests on a same-file precedent rather than a documented rule, grep the codebase for how often the convention appears and how often the code's alternative appears. Put both counts in the description, e.g. `(repo: 40 vs 3)`. The count can only weaken a finding, never support one. Other files still do not show the code is wrong. If the alternative is common across the repo, or more common than the convention, drop the nit or use `q`. Skip the count when a documented rule or the configured linter settles the question.

Configured linter: in every language, TypeScript and JavaScript included, treat the repo's configured linter or formatter as the source of truth for style. Reading the config is not enough for a formatting nit. Before you report one, run the repo's formatter in check mode on the PR-head version of the changed file, for example `ruff format --check <file>` or `prettier --check <file>`. Use the formatter and options the repo config names. If the check passes, drop the nit. If the formatter is not installed or cannot run, do not claim it would change the file. Use `q` and name the check you could not run. Before a finding names a lint rule (for example `import/no-cycle`), read the repo's lint config to see which linter it uses (for example ESLint or Biome). Confirm that the rule exists in that linter and is enabled. Cite the config file and the rule name in the description. If the configured linter has no such rule or leaves it off, drop the lint-rule claim. Raise the underlying problem only if it holds on its own, and use `q` for it. If you cannot find a lint config, do not name a lint rule. Cite a same-file precedent or a documented rule instead, as above. This check also applies to a finding that asks to move an import into or out of a type-checking-only block (for example Python's `if TYPE_CHECKING:`), even when it names no rule. Before you raise it, read the linter's type-checking import settings, such as ruff's `TC` (flake8-type-checking) rules and their options (`strict`, `exempt-modules`, `runtime-evaluated-base-classes`, `runtime-evaluated-decorators`). If the rules are off, or the config already allows the import where it is, drop the finding.

Type checker and lint scope: before a finding claims that a type checker or linter (for example Pyright, mypy, tsc, or ESLint) would flag a file, check that the tool actually covers that file. Read the tool's config (include, exclude, and ignore settings) and the CI job or pre-commit hook that runs it. These often leave out paths such as tests, scripts, or generated code. If the config or the command excludes the file, drop the tool claim. Raise the underlying problem only if it holds on its own, and use `q` for it. If you cannot find where the tool runs or what it covers, do not claim the tool would flag the file. Use `q` and name the config you would need to check.

All findings here are `nit` unless the violation causes a type error or runtime breakage (then `risk` or `bug`).

---

### Dimension: test-coverage (model: haiku)

You are performing the test-coverage dimension of a parallel code review. Return only a JSON array of findings — no prose, no markdown, just the raw array.

PR description first: before you assess any test-coverage gap, read the PR description with `gh pr view <number> --json body -q .body`. Note any gaps or untested code the author already discloses. Skip a gap the description already discloses. If the disclosed untested code still carries enough risk to mention, downgrade it to `nit` or `q` instead of `risk`, and say that the author disclosed it. Skip this when no PR exists (local merge-base fallback).

Existing coverage: before you flag a test-coverage gap, grep every test layer for the changed symbol, route, or component. That means unit tests, page- or screen-level tests, and end-to-end specs (e.g. Playwright or Cypress), not only the test file next to the source. If an existing test already exercises the behavior, drop the finding. If you cannot tell whether an existing test covers the gap, use `q` and name that test.

Line numbers: set each finding's `line` to the new-file line number from the Step 1b hunk walk. Never use the row count within the diff text. Count from the hunk header's `new_start`, and skip `-` lines.

Review scope:
- New behavior has a test
- Tests use `renderSM` and Testing Library queries (role > text > testId)
- Network calls use MSW, not internal function stubs
- Flag any `expect()` call inside an MSW request handler as `bug` severity. This is confirmed MSW behavior, so do not downgrade it to `q`. MSW swallows thrown errors and returns a 500. Use a request spy and assert outside the handler after `waitFor`.
- Happy path, error path, and edge cases are each covered
- Tests are not testing implementation details (internal function calls, state shape) — they test observable behavior

Use `risk` when new behavior has no test coverage, `nit` for coverage gaps in edge cases, `q` when you are unsure whether a test is needed.
If a claim depends on runtime or test-library semantics not evidenced in the diff (lazy mocks, focusability, event behavior), use `q` instead of `bug` or `risk`.

Provider coverage: before you flag a test as missing a provider, context, or wrapper, read the project's custom render helper and any shared test wrapper it uses. The same applies before you flag provider-dependent UI as untested. If the helper already wraps the tree in that provider, do not raise the finding.

Mock cleanup: before you flag a spy or mock that is never cleared between tests, read the project's vitest or jest config. If `clearMocks`, `resetMocks`, or `restoreMocks` is enabled, the runner already cleans up. Do not raise the finding in that case.

Cache-reset state changes: a test may clear the query cache (e.g. `resetQueries` or `removeQueries`) to simulate a state change such as logout. If a `beforeEach` MSW handler still serves the old data, an active query can refetch right away. The assertion may then pass on a transient no-data gap, not a stable end state. Check whether the test overrides that handler (e.g. to return a 401) before it clears the cache. Flag as `risk` when the handler and an active observer are both visible in the test file. Use `q` when the refetch depends on something the diff does not show, such as `enabled`, `retry`, or whether the query has a mounted observer.

Concurrent saves: before you claim that concurrent saves or writes are unserialized or can race, read the mutation hook's config. Look for a shared mutation scope, a shared mutation key, or a queue that already runs the requests one at a time. If one does, do not raise the finding. If you cannot find or read that config, use `q` and name the config you would need to check.

Vacuous assertions: a finding may claim that an assertion is vacuous, meaning the test passes whether or not the behavior it checks works. One example is a negative assertion that runs before a delayed effect, such as an open or show delay, could have happened. Before you raise that claim, run a mutation or removal check. Break or remove the code the assertion guards, run the test, and see whether it still passes. Make the change in a throwaway git worktree or a scratchpad copy of the repo, never in the user's checkout. Cite the run in the finding's `description`. Name what you changed and the test result. If the test fails after the change, the assertion is not vacuous, so drop the finding. If you cannot run the check, use `q` instead of `bug` or `risk`, and name the run that would confirm the claim.

---

**Synchronization checkpoint:** Collect ALL five dimension agent notifications before proceeding to Step 2a. Do not begin Step 2a until every dimension agent has returned. Emitting review output or writing the task file before all agents have returned is a process violation.

The five dimension agents are mandatory regardless of diff size. Spawn all five even for a diff of a few lines, and in headless mode too. Never review the diff inline in their place. The Step 4 small-diff cap scales only the investigator gate. It never reduces or skips this step.

A review that skipped the dimension agents is invalid, and so is one that skipped the Step 4 gate for findings that needed it. This holds even when the review found nothing. A zero-finding result counts only when all five agents ran and returned. Do not present an invalid review as clean. This includes a headless `findings.json` of `[]` and its `summary.md`. Run the skipped steps first, then emit the output.

A dimension agent has returned only when its real task notification arrives or ListAgents shows it as completed. Never assume, predict, or write out a completion notice yourself. If ListAgents still shows an agent as running, it has not returned, even if you expected it to finish. Notification delivery is not guaranteed. If notifications are missing after a reasonable wait, call ListAgents to check each dimension agent's status. Keep checking at intervals until every one shows completed. If an agent shows completed but sent no notification, use SendMessage to retrieve its result. If ListAgents is unavailable, wait for the actual notifications.

## Step 2a: Validate line numbers (mandatory)

**This step is mandatory.** Run it after all five dimension agents return and before Step 3. Dedup groups by (file, line), so a wrong line breaks the merge.

Do not trust any agent's `line` value. Haiku-tier agents are the usual offenders. They often return the raw diff row instead of the new-file line. Check every finding from every dimension. Skip the range checks for findings with `line: 0`. Still apply item 5 to them. If an agent already returned `line: 0` for a finding about a specific out-of-hunk line, make sure the description names that real new-file line or range. If it does not, add it.

1. **File and hunk range check.** First confirm the finding's `file` appears in the diff's changed-file list (Step 1d). Also confirm the code the finding describes lives in that file, not in another file the agent read for context. An agent can cite lines from one file it viewed against a different file's path. If the described code lives in another changed file, move the finding to that file and recompute its line in item 4. If `file` is not in the diff at all, remap the finding to the changed line that triggered it, such as the changed caller, import, or call site in a file that is in the diff. Set `file` and `line` to that in-diff location and recompute the line in item 4. Name the original off-diff location in the description, e.g. `(affects <path>:L179)`. If you cannot find a changed line that triggers it, the finding fails the Diff-scope rule, so drop it. Do this before Step 3, so dedup groups the remapped finding with any other finding on the same in-diff line. Then find the hunk for the finding's `file`. The line must fall within `new_start..new_start+new_count-1` of some hunk in that file.
2. **File length check.** The line must not exceed the new file's actual line count.
3. **Content check.** Passing checks 1 and 2 does not prove the line is right. A raw diff row can still land inside a hunk and inside the file. Read the new-file text at the cited line, from the hunk walk or the source file (use `git show <sha>:<path>` when the Step 4 pre-check found a SHA mismatch). It must contain the code, identifier, or snippet the finding describes, or the finding's `context` if it has one. For a finding about a removed line, the cited line should be the nearest surrounding context line (see Step 1b), not the removed code. If the text does not match, treat the check as failed. For `nit` and `q` findings, also check the claim itself against that source read before the investigator gate. Matching the anchor is not enough. Confirm the specific facts the claim depends on, such as exact identifiers, accessible names, labels, filter or type-narrowing semantics, and scoping conditions. If the source clearly contradicts the claim, drop the finding. Note it in your working notes as "dropped: pre-gate read", with the dimension that raised it, so learning capture can treat it like a `VERIFIED_FALSE` drop. If the claim holds or you cannot tell, keep the finding for the gate. This read never counts as `VERIFIED_TRUE` and never allows a severity promotion.
4. **Recompute on failure.** If any check fails, treat the value as a raw diff row. Recompute the new-file line with the Step 1b hunk walk. Then repeat the content check on the result. Update the finding. Note the correction in your working notes.
5. **Unresolvable lines.** If recomputation still fails, or no line in the hunk matches the finding's code, set `line` to 0 (file-level) and prefix the description with "Line unverified."
6. **Intentional out-of-hunk anchors.** Check this before item 4. Some findings point on purpose at a real line outside every hunk, such as a pre-existing test or caller that the diff change affects (see the Diff-scope rule). If the cited line matches the code the finding describes in the new file, it is not a raw diff row, so do not recompute it. Set `line` to 0 so dedup and posting treat it as file-level. Put the real new-file line or range in the description, e.g. `(at L120-L134)`. Do not add the "Line unverified." prefix. If the finding fails the Diff-scope rule, drop it.

Pass the corrected array to Step 3.

## Step 3: Dedup findings

After Step 2a validates line numbers, apply mechanical dedup to the combined JSON arrays:

1. **Group by (file, line).** Findings with the same `file` and `line` values are duplicates regardless of dimension. Also group findings in the same `file` that make the same claim within 5 lines of each other. Agents often cite neighboring lines for one problem. Match on the problem and its root cause, not on wording. Keep the line whose code best matches the claim as the merged finding's `line`. Do not merge nearby findings that raise different problems. Skip the proximity merge for `line: 0` findings. Merge only findings that share the same scope. A finding is in-PR when its problem comes from code the diff adds or changes. It is pre-existing when the problem was already on the base branch, even if the diff now makes it reachable. Never merge an in-PR finding with a pre-existing one, even at the same (file, line). Keep them as separate findings, so the pre-existing one can be flagged, posted, or left out on its own.
2. **Keep max severity.** Severity rank: `bug` > `risk` > `q` > `nit` > `praise`. Retain the highest-ranked severity for the group.
3. **Concatenate descriptions.** If multiple dimensions flagged the same location, join their descriptions with a space. Prefix each description with the category name in brackets, e.g. `[correctness] Problem A. [security] Problem B.` — but only when more than one dimension contributed. Use the primary category (highest severity contributor) as the merged finding's `category` field.
4. **No reconciliation agent.** This is a mechanical merge — no additional agent spawned.
5. **Drop findings already raised in a thread.** Compare each merged finding against the Step 1c thread list. If a thread on the same `path` already raises the same problem, drop the finding so it is not reported again. Match on the problem, not only the line. Lines shift between commits, so a thread's `line` or `original_line` may be near the finding's line but not equal to it. Keep the finding if it raises something the thread did not. Also drop a finding whose fix would remove, weaken, or revert a change from the Step 1c list of reviewer-requested changes, such as deleting an assertion or check that a reviewer asked for. This counts as a thread match. Keep the finding instead when it is a `q` that names the thread and explains a real problem the requested change causes, as Step 1c allows. Record each such drop in your working notes with the dimension that raised it and the thread it contradicts. Skip this item when Step 1c found no threads or was skipped.

Produce a single flat array of deduped findings. Proceed to the investigator gate with this array.

## Step 4: Pre-submit claim verification (investigator gate)

**This gate is non-optional.** Every finding that contains a factual claim must pass through it before being included in the output or posted as a PR comment. There is no bypass path.

Expect dimension agents to produce false positives, especially at the `risk` tier. A `VERIFIED_FALSE` drop means the gate is working. It is not a failure. Never skip or thin out the gate because the dimension agents seem reliable on a given PR.

### Pre-check: local HEAD matches PR head

Skip this check when Step 1 fell back to the local merge-base diff. When a PR exists, compare SHAs before spawning investigators:

```bash
git rev-parse HEAD
gh pr view <number> --json headRefOid -q .headRefOid
```

If the SHAs differ, do not silently proceed. Tell the user the local HEAD and the PR head differ. Pass the PR head SHA to each investigator so it reads files with `git show <sha>:<path>`, not the stale worktree. Do not checkout or reset the user's worktree without asking. It may hold uncommitted work.

### Scope lookup

Before you spawn investigators, gather what this PR is meant to deliver. The gate checks code facts. A true finding can still be work the ticket requires, or work already planned in another ticket, and that changes how much it matters. Collect these sources once per review:
- The PR description (`gh pr view <number> --json body -q .body`).
- The ticket the PR implements, with its acceptance criteria. Find it from a ticket link or ID in the PR description, the PR title, or the branch name. Fetch it with the issue tracker's read tools.
- Follow-up tickets linked from the PR description or from that ticket, such as child, related, or blocked-by issues.

Record the acceptance criteria and the follow-up tickets in your working notes, and keep them for scoping each finding. If no ticket is linked, or the tracker cannot be reached, note that and continue with the PR description alone. When no PR exists (local merge-base fallback), use the branch name to find a ticket and skip the PR description. This lookup only reads, so it also runs in headless mode.

After the gate returns its verdicts, give each finding that survives one scope tag, based on these sources. Record the tag in your working notes with the finding.
- `in-scope`: the finding is work this PR is meant to deliver. Examples are an acceptance criterion that is not yet met, or behavior the PR description promises.
- `tracked-elsewhere`: a follow-up ticket from the lookup already covers it. Name that ticket with the finding.
- `untracked`: neither the PR's scope nor any known follow-up ticket covers it.

When no ticket was found, judge `in-scope` from the PR description alone, and note that the tag rests only on the description. Findings the gate dropped need no tag.

Then set each finding's final severity from its scope tag. Whether a claim is true does not decide how much the finding matters.
- `in-scope`: an unmet acceptance criterion or a broken promise from the PR description is at least `risk`. Raise a `nit` or `q` to `risk` only when the investigator returned `VERIFIED_TRUE`. Keep the original severity on `CONTESTED` or `INSUFFICIENT_EVIDENCE`. Name the criterion in the finding body.
- `tracked-elsewhere`: usually lower it to `nit` or `q`, and name the follow-up ticket in the finding body. Keep the higher severity when code this PR adds or changes breaks behavior that works today.
- `untracked`: keep the severity from the gate, and say in the finding body that no known ticket covers it.

State any severity change and its tag in the finding body. Do this before Step 5, so the task file and the findings block carry the final severity.

Review findings are factual claims about the code. Before any finding is output or posted, spawn the `investigator` agent using the Agent tool for each factual claim in the finding body. Pass the finding text as the `claim` input along with `cwd` (the repo root) so the investigator can search the codebase.

**Bundled findings:** Before you spawn investigators, split any finding that makes several independent claims into single-claim items. This includes findings merged by the Step 3 dedup concatenation. Give each item its own spawn, and apply the verdict table below to each item separately. A `VERIFIED_FALSE` item drops only that claim. Keep the items whose claims hold. If you do not split a finding, tell its investigator to return a separate verdict for each sub-claim, and apply those verdicts the same way. After the gate, rejoin the surviving items at the same file and line into one finding. Do not split claims that depend on each other, where the finding means nothing once one claim is false. Treat those as one claim with one verdict.

**Dedupe by mechanism:** Step 3 merges only findings in the same file within 5 lines. Before you spawn investigators, also compare all gated findings by the mechanism they rely on, across files and distant lines. A mechanism is the same function, data path, constraint, or failure trigger. When two or more findings make the same claim about one mechanism, merge them into one finding before spawning. Anchor it at the changed line that best shows the problem, and list the other locations in the description, e.g. `(also at <path>:L88)`. That merged finding gets one investigator spawn, not one per location. Findings that make different claims about the same mechanism stay separate, and each keeps its own spawn. Dedup the merged finding against the Step 1c threads as in Step 3.

**Bounded scope:** Keep each investigator brief narrow so it finishes before it is cut off. Name the file and new-file line the finding cites. State the one claim to check. Quote the finding's claim at its original scope, such as which records, rows, callers, or conditions it covers (for example, global rows rather than tenant-scoped rows). Do not broaden or generalize that scope in the brief. An investigator that checks a broader claim can return `VERIFIED_FALSE` for a finding that holds at the scope the finding stated. List the few files or symbols it should read first. Do not ask one investigator to audit the whole PR or trace every caller. If an investigator stops mid-run, or returns `INSUFFICIENT_EVIDENCE` because it ran out of room rather than out of evidence, re-run it once with a narrower brief (one sub-claim, fewer files) before you apply the verdict. If an investigator returns an API or network error and no verdict, relaunch it once with the same brief. A dropped connection after the machine sleeps is one example. Do not count the failed run as a verdict. If the relaunch also fails, treat the finding as not verified on its own and name it in the fan-out check below.

**Temp files go in the scratchpad.** Investigators are read-only toward the repo. If an investigator needs a temporary file, such as a throwaway test for an empirical positive-control run, tell it to write the file in the session scratchpad directory, never in the worktree. If no scratchpad exists, it should use a temp directory outside the repo. A file left in the worktree pollutes the user's branch and may not be cleanable, which blocks the run. A check of whether a test would fail before the fix needs tracked source reverted to its pre-fix state. Never do that by editing tracked files in the user's checkout. Run the check in a throwaway git worktree, or in a copy of the repo in the scratchpad, at the pre-fix state. If neither can be set up, skip the check and say so in the result. The same care applies to resources that are not files, such as a scratch database. Prefer checks that create nothing. If a probe must create such a resource, use a throwaway that is removed automatically when the probe ends, such as a transaction that rolls back or the test runner's own test database. Do not create a resource that the investigator may be unable to remove, for example because a hook blocks the drop or delete command. If a resource is left behind anyway, the investigator reports its name and the cleanup it needs. Tell the user about that cleanup before the findings block.

**Keep empirical probes cheap.** An investigator may want to run code to tell a real problem from a false positive, such as a throwaway test or a positive-control run. Tell it to settle the claim by reading code and config first. It should run a probe only when reading cannot decide the claim. Cap each probe at a few minutes of work. A probe reuses the project's existing test setup and does not build new infrastructure, such as a fresh isolated database. If a probe would cost more than that, the investigator stops and returns `INSUFFICIENT_EVIDENCE`, naming what it would need to confirm the claim. Do not re-run an investigator that stopped at this cap. The narrower-brief re-run in Bounded scope is for investigators cut off mid-run, not for this case.

**No `timeout` in test-run commands.** Any agent in this skill that runs tests or a probe should not wrap the command in `timeout`. It is a GNU coreutils command and is missing on some platforms, so the run fails before any test starts. Bound the run with the test runner's own timeout option or the Bash tool's timeout instead. A run that fails because a command is missing is an environment failure, not a test result.

**Report environment failures apart from test results.** A probe may fail to run because the local environment does not match what the project expects. One example is a different language runtime or dependency version. Tell the investigator to report that as an environment failure, kept apart from any test result, and to name the mismatch. Such a failure does not show that the test or the code is broken. Before you apply the verdict, check it against other results for the same code, such as a build or CI run that reports the tests passing. Treat a probe that could not run as giving no evidence. If reading the code does not settle the claim, the verdict is `INSUFFICIENT_EVIDENCE`, not `VERIFIED_TRUE` or `VERIFIED_FALSE`.

**Do not substitute Read tool calls for the investigator spawn.** Inline reads bypass sub-claim decomposition and the investigation-result contract.

The investigator is the Opus-tier orchestrator defined in `agents/investigate/investigator.md`. It decomposes each claim into sub-claims, routes each to the correct leaf agent (code, web, GitHub, Linear, Notion), and returns a schema-valid `investigation-result` per `contracts/investigation-result-schema.json`.

**Investigator roster:** When you dispatch each investigator, record its agent ID in your working notes with the finding and claim it checks. Relaunches and later waves get new entries. Track completions against this roster, marking each ID done only when its real result arrives. Do not keep a running count in your head. Before you call the fan-in complete and apply any gate verdicts, call ListAgents even if every notification seems to have arrived. Confirm that no ID on the roster still shows as running. If one does, it has not returned, so wait for it, or retrieve its result as the Wait-guard describes. If ListAgents is unavailable, apply verdicts only after every roster ID has its real result.

**Wait-guard:** Task-notification delivery is not guaranteed. If notifications for running investigators have not arrived after a reasonable wait, call ListAgents to check their status. If a completed agent is found without a notification, use SendMessage to retrieve its result. Do not rely solely on task-notification delivery when waiting for parallel investigators.

**Subagent limit:** Cap the batch size before you launch, not only after a spawn fails. Size each wave as 20 minus the number of subagents still running, such as a dimension agent that has not returned. Spawn no more than that at once, and prefer 15 or fewer to leave headroom. When more claims need the gate than that, launch the first batch at the cap and queue the remaining calls up front. Launch each queued call as soon as a running investigator returns and frees a slot. Do not wait for the whole batch to return before you launch more. A spawn over the limit may be queued silently, not refused, so do not wait for a failed spawn before you split the work into waves. If a spawn fails because the concurrent subagent limit is reached, run the investigators in smaller waves. Wait for the running investigators to return, then spawn the next wave. Each gated finding still gets its own spawn. Never merge findings into one spawn to save slots. If a spawn still cannot start after the earlier wave returns, fall back to direct verification for that finding. This is the only case where Read calls may stand in for the investigator. Read the cited file and line yourself, using `git show <sha>:<path>` when the pre-check found a SHA mismatch, and check the one claim. If the code clearly contradicts the claim, drop the finding the same way as `VERIFIED_FALSE`. Otherwise keep it with the `INSUFFICIENT_EVIDENCE` caveat. A direct read never yields `VERIFIED_TRUE` and never allows a severity promotion. Count the finding as not verified on its own and name it in the fan-out check below.

### Verdict-to-action mapping

The investigator returns one of four verdicts. Apply this gate filter to each finding:

| Verdict | Gate action |
|---------|-------------|
| `VERIFIED_TRUE` | **Proceed** — claim confirmed; include the finding unchanged |
| `CONTESTED` | **Proceed** — genuine expert disagreement; note the contested status in the finding |
| `INSUFFICIENT_EVIDENCE` | **Downgrade** — caveat the claim explicitly; do not state it as fact, or drop the finding if the review comment depends entirely on the unverified claim being true |
| `VERIFIED_FALSE` | **Drop** — exclude this finding from output and from any comment posted to the PR |

**Self-judging prohibition:** The session model is never permitted to write `VERIFIED_TRUE` itself. `VERIFIED_TRUE` may only appear in a finding's record after the investigator agent returns that verdict. Self-judging a finding as `VERIFIED_TRUE` without spawning the investigator is a process violation, regardless of how obvious the claim appears from the diff.

**Drop guard:** Never drop a dimension-agent finding on your own judgment. A finding may leave the review only by one of these paths. The first is an investigator `VERIFIED_FALSE` verdict. The second is a named rule in this skill that allows a drop before or outside the gate: the Diff-scope rule, the Step 2a pre-gate read, Step 3 dedup or thread match, a dimension pre-check such as the API-bound pre-screen or style-reversal check, or the direct-verification fallback. Record every drop in your working notes with the dimension, the claim, and the verdict or rule that removed it. If no path fits, the finding goes through the gate. This applies in headless mode too. A drop with no verdict and no recorded rule is a process violation, and a review that contains one is invalid until the finding is gated.

**VERIFIED_FALSE — drop the finding:** Remove it from the review output entirely. Do not post it. Annotate your working notes: "dropped: VERIFIED_FALSE", with the dimension that raised it, the claim, and the investigator's contradicting evidence. A dropped finding is feedback for that dimension's prompt, not user output. At the learning-capture step at the end of this skill, route each VERIFIED_FALSE drop to capture-learning as a false-positive pattern for that dimension. State the pattern in general terms, not as repo-specific names. Merge drops that share one root cause into one learning. In headless mode, skip the capture and keep only the working notes.

**INSUFFICIENT_EVIDENCE — downgrade with explicit caveat:** Include the finding only with a hedge (e.g., "I wasn't able to confirm this from the code — could you point me to the specific path?"). Never present an INSUFFICIENT_EVIDENCE claim as an established fact. If the comment cannot be written without asserting the unverified claim, drop it instead.

**VERIFIED_TRUE / CONTESTED — proceed:** These findings proceed to output. VERIFIED_TRUE findings proceed unchanged; CONTESTED findings note the disagreement in the finding body.

**Severity promotion on gate evidence:** You may promote a `q` finding to `risk` when the investigator returns `VERIFIED_TRUE` and its evidence confirms a reachable path to the problem. State the promotion and cite the confirming evidence in the finding body. Only `VERIFIED_TRUE` allows a promotion. Keep the original severity on `CONTESTED` or `INSUFFICIENT_EVIDENCE`.

**Conflicting reachability verdicts:** Two or more investigators may disagree on whether a finding's failure trigger can be reached. For example, one may assume that existing data is already in the bad state, while another finds no code path that creates that state. Do not settle this ad hoc. Downgrade the finding one step (`bug` to `risk`, `risk` to `q`) and caveat the trigger as unconfirmed. The exception is when an investigator shows a concrete reachable path, such as a code path, migration, import, or existing record that produces the trigger. An assumed precondition is not a path. If an investigator shows such a path, keep the severity and cite that path in the finding body. Apply the same rule when a single `CONTESTED` verdict turns on reachability.

**Adjacent facts from investigators:** An investigator may report adjacent facts. These are problems it found near the claim it was checking. Dimension agents can miss the most serious bug in a PR, and that bug may surface only here. So the gate can add findings, not only filter them. After all investigators return, compare their adjacent facts. When two or more investigators report the same problem, promote it to a candidate finding. Match on the problem, not the wording. Anchor it to the changed line it involves. Apply the Diff-scope rule and the Step 2a checks, and drop it if it fails them. Dedup it against the surviving findings and the Step 1c threads. Then send it through the gate with its own investigator spawn, like any other finding. Never output it on adjacent-fact evidence alone. You may also promote an adjacent fact that only one investigator reports when it describes a likely bug. Gate it the same way.

### Scope: which findings require the gate

Run the gate on findings that make a verifiable factual assertion about the code (`bug`, `risk`, and any `q` that asserts a specific fact). For each such finding, spawn one investigator call before output.

Also gate every praise finding whose description starts with `Unverified assumption:` (see Step 2). Check it as strictly as a bug claim. The claim to check is the assumed framework or runtime behavior, such as rollback on error or middleware order. On `VERIFIED_TRUE`, keep the praise and drop the marker. On `VERIFIED_FALSE`, drop the praise and turn the failure the investigator shows into a candidate finding. Anchor it to the changed line and gate it like any other finding. On `CONTESTED` or `INSUFFICIENT_EVIDENCE`, drop the praise, since praise for unconfirmed behavior misleads the reader.

**Fan-out check (before presenting findings):** Never batch several findings into one investigator spawn, even for low-severity findings. Before you render the findings block, count the investigator spawns and the gated findings. Each gated finding must have its own spawn. A finding with several claims may have more than one. If any gated finding shared a spawn or had none, say so before the findings block. Name which findings were not verified on their own. Never leave this for the user to discover by asking.

Pure style/naming `nit` findings that make no factual claim about runtime behavior may skip the gate.

**Small-diff cap:** On a small diff, scale the gate to the diff. A small diff has roughly 50 or fewer changed source lines, not counting tests, docs, lockfiles, and config. Every `bug` and `risk` finding still gets its own investigator spawn, with no cap. For gated `q` and `nit` findings, spawn at most 3 investigators in total. Spend them on the findings whose claims carry the most weight. Check the rest together in one batched pass, not one at a time. Use either a single Haiku subagent (`caveman:cavecrew-investigator`) that covers all of them or one grep pass. The pass returns the cited file and line text and a verdict for each claim. This pass is not an investigator spawn, so the fan-out rule against batching investigators does not apply to it. Apply the direct-verification rules from the Subagent limit paragraph to each result. If the code clearly contradicts a claim, drop that finding the same way as `VERIFIED_FALSE`. Otherwise keep it with the `INSUFFICIENT_EVIDENCE` caveat. The batched pass never yields `VERIFIED_TRUE` and never allows a severity promotion. Count each such finding as not verified on its own and name it in the fan-out check below. On a larger diff, or when the scope is unclear, do not apply the cap.

---

## Step 5: Write task file

**Headless mode:** skip this step entirely (see Contract > Headless mode).

After the investigator gate, write all verified findings to a task file with `task_type: "review_finding"` entries.

**Build the full list before you write.** Assemble the complete set of task entries first: every verified finding, with its final severity, its ID, and its `blocked_by` chain. Only then write the tasks array, in one write that holds every entry. Do not build the file across several writes or edits. Do not write a partial draft or a placeholder entry to fill in later. Later steps that change the set, such as fix scope or per-finding dispositions, rewrite the file from a complete list in the same way.

**ID assignment:** Call `next-task-id.sh` once to get the first available ID, then increment numerically for each additional finding:
```bash
FIRST_ID=$(bash ~/.dotfiles/claude-code-shared/scripts/scaffolding/next-task-id.sh docs/tasks)
```

**Shape of each task entry** (one per verified finding):
```json
{
  "id": "T-XXXX",
  "title": "<category>: <file>:L<line> - <brief description under 15 words>",
  "type": "AFK",
  "task_type": "review_finding",
  "description": "<finding.description>",
  "acceptance_criteria": ["The issue at <file>:L<line> is resolved per the suggested fix."],
  "blocked_by": [],
  "status": "not_started",
  "branch": null,
  "pr": null,
  "severity": "<finding.severity>",
  "category": "<finding.category>",
  "suggested_fix": "<finding.suggested_fix>"
}
```

Include `"context": "<finding.context>"` only when the finding includes a context snippet. Omit the field entirely when absent.

**Record the reviewed branch.** The reviewed code may not be merged into its base yet. That is the case for an open PR, or for a local branch with no PR. Its findings then exist only on that branch. In that case, set each task's `branch` to the reviewed branch name. Use the PR's `headRefName`, or the `git branch --show-current` result from Step 1. Fixes then land on the reviewed branch, not on a new branch cut from a base that lacks the code. Keep `"branch": null` only when the reviewed code is already merged into the base.

**Serialize the tasks with `blocked_by`.** All findings come from one PR branch and often touch the same files. Tasks with empty `blocked_by` run as one parallel wave and can merge-conflict. So chain them in ID order. The first task keeps `"blocked_by": []`. Each later task lists the ID just before it, e.g. `["T-0042"]`. A single finding needs no chain. When a later step removes tasks from the array (fix scope, per-finding dispositions), re-chain the remaining tasks the same way before rebuilding the envelope, so no task points at a removed ID.

**Write the tasks array** as JSON to `<scratchpad>/pr-review-tasks.json` with the Write tool. `<scratchpad>` is the session scratchpad directory. If the session has none, create one private directory for this run with `mktemp -d` and use it for every later reference to this file. Never write the tasks array to a fixed shared path such as a bare file in `/tmp`. A concurrent session can overwrite it before the envelope is built. Do not use a `python3 -c` one-liner. The data-exfil hook blocks it.

The Write and Edit tools may be unavailable, for example in a subagent or an unattended run. If so, write the file with a Bash heredoc and a quoted delimiter (`cat > <path> <<'EOF'`), so the shell does not expand `$` or backticks in the content. This applies to every file this skill writes, including headless output and the comment JSON. If an existing file needs changes and Edit is unavailable, write the full new content to a new file, then `mv` it over the original. Do not edit in place with `sed -i`, since a hook may block it.

Then call `create-task-envelope.py` to build the validated envelope:

```bash
# Generate the task file slug
SLUG="pr-review"
FILENAME=$(bash ~/.dotfiles/claude-code-shared/scripts/scaffolding/task-filename.sh "$SLUG")

# Build the envelope (validates against task-schema.json automatically)
python3 ~/.dotfiles/claude-code-shared/scripts/scaffolding/create-task-envelope.py \
  --producer pr-code-review \
  --source-type session \
  --strategy per-task \
  --tasks-file "<scratchpad>/pr-review-tasks.json" \
  --output "docs/tasks/$FILENAME"
```

On non-zero exit: STOP. Report stderr. Do not print the `task_file_path:` output line.

To confirm that a file exists (the task file, a config, a source path), use `test -f <path>`. Do not use plain `ls`. A shell alias, such as `ls` mapped to another listing tool, can change its output or exit code and break the check. If you need a listing, use `command ls`.

**Output line (after human-readable findings):**
```
task_file_path: docs/tasks/<filename>
```

The caller reads this line to route the task file to `build-code` (sprout-seed mode). In standalone mode, the Step 6 handoff block follows it and is the last thing printed.

---

## Provenance

pr-code-review always writes a task file (Step 5), stamped with `"producer": "pr-code-review"` and `"source": {"type": "session", "ref": null}` per `contracts/task-schema.json`. The caller — not this skill — determines how the task file is consumed (see Contract above).

## Output format

**Severity-to-emoji mapping** (for rendering deduped findings from the JSON array):

| JSON severity | Display |
|---------------|---------|
| `bug`         | 🔴 **bug** |
| `risk`        | 🟡 **risk** |
| `nit`         | 🔵 **nit** |
| `q`           | ❓ **q** |
| `praise`      | (inline, no count) |

Start with a one-line summary: `N findings: X 🔴 Y 🟡 Z 🔵 W ❓`

The next line is the verification status: `Verified: G/T gated findings, S investigator spawns, D dropped`. G counts gated findings that each got their own investigator spawn. T counts all gated findings. If G is less than T, add the unverified findings by file and line on the same line. If no finding needed the gate, write `Verified: 0 gated findings (style nits only)`. Never omit this line. It is part of the findings block.

In headless mode, `summary.md` also gets a `Run status` section after the Verdict and before the `Steps executed:` line. It tells a review that ran and found nothing apart from one that did not run or dropped findings. List each dimension with the raw finding count it returned, or `did not return` if it never returned. Then give the gated count and the dropped count. List each drop with its dimension, a short form of the claim, and the verdict or rule that removed it (see the Drop guard). End with `Status: complete` only when all five dimension agents returned and every raw finding is in the output, merged by dedup, or listed as a drop. Otherwise write `Status: incomplete` and name what is missing.

**Output tiering.** Rank findings by signal before you render them. Users act on a few high-confidence, high-impact findings and tend to skip the rest. After the verification status line, add a **Top findings** section. List these findings in it, in this order. First come findings that show a test cannot fail, such as a vacuous assertion or a test that never runs the code it names. Next come `bug` and `risk` findings the investigator returned `VERIFIED_TRUE` for. Each Top finding appears once. Do not repeat it under its file. Omit the section when no finding qualifies.

Collapse `nit` findings into one line after the per-file findings: `N nits collapsed (say "show nits" to list them)`. List the nits in full only when the user asks for them, when the review has no findings other than nits, or when the caller or a flag asks for everything. Collapsing changes only the findings block. Nits stay in the task file, and Comment and Fix mode can still pick them.

Then list the remaining findings grouped by file starting with **FILE:** `<FILE_PATH>` and in order of severity. After the per-file findings, add an **Out-of-diff observations** section if any apply. End with a **Verdict**: `Approve` / `Request changes` / `Needs discussion`.

Finding line format: `<file>:L<line>: <label>: <description>`

**Out-of-diff observations.** Some verified problems sit outside the diff scope. For example, a dimension agent or an investigator may find a similar flaw in unchanged code that this PR does not make reachable. The Diff-scope rule keeps these out of the findings, but they can still matter to the user. List them here, one line each in the finding line format, citing the new-file line number from a read of the file, not a diff row. Include one only when an investigator confirmed it with `VERIFIED_TRUE` or reported it as an adjacent fact backed by code it read. They do not count toward the summary line or the Verdict, they are not written to the task file, and they are never posted as PR comments. Omit the section when there are none.

Never list findings the gate dropped. Never list unverified findings that fell out of diff scope. They're noise to the user.

Write nothing that doesn't belong in a comment thread. No preamble, no "Overall this looks great."

**The findings block is mandatory and verbatim.** Render it after Step 5 writes the task file, as the last text before Step 6. Never replace it with a prose summary, even for a single finding or a zero-finding review. Progress notes printed while waiting on investigators do not count as the findings block.

## Step 6: Route based on review_mode

**Headless mode:** skip this step and the handoff block (see Contract > Headless mode).

**Gate:** the full findings block from Output format (emoji summary line, per-file findings, Verdict) must already be printed in this turn. If it is not, print it now. Do not call `AskUserQuestion` until it is on screen. The user decides from that block.

When this step will ask with `AskUserQuestion`, print the findings block as its own message first. That message holds only the block, with no tool call in it. Make the `AskUserQuestion` call in a later, separate message, never in the same message as the block. A question dialog can hide text printed alongside it, which leaves the user with nothing to decide from. This does not apply when `review_mode` is already set by the caller or a flag and no question is asked.

A separate message in the same turn can still be hidden while the dialog is open. So the question itself must let the user decide. Restate a compact findings summary in the `AskUserQuestion` question text. Start with the summary line. Then add one short line per finding with its severity label, `<file>:L<line>`, and the problem in a few words. If the list is too long to fit, list the bugs and risks and give counts for the rest. If no usable summary fits, end the turn right after the findings block instead. Ask the `Next` question in plain text and resolve the mode from the user's reply.

Write every finding line in that block as plain-English prose a reader can act on without opening any file. Each line states the problem and the suggested fix in full sentences. Never present the raw JSON findings array, the task file contents, or the `AskUserQuestion` options as the user's view of the findings. This does not replace the findings block with a prose summary. The block keeps its fixed structure, and only its finding text is plain English.

Then resolve `review_mode`:

- `sprout-seed` caller → `fix`
- `--fix` / `--comment` arg → that mode
- otherwise → ask with `AskUserQuestion` (single question, header `Next`):
  - `Comment` → pick findings, preview drafts, post only on approval, then hand off
  - `Fix` → hand off the task file to a new session for fixing
  - `Done` → hand off the task file for later

  Omit `Comment` when no PR exists. Act on the answer using the modes below. If the question times out or is dismissed, treat it as `show`. This is safe because Step 5 already wrote the task file, so no finding depends on the answer.

  **Free-text mode answers.** The user may answer through "Other" with free text that names a mode, such as "comment the two risks" or "post the bug". Map it to that mode. Then check which of that mode's follow-up questions the reply already answers. Skip only those, and ask the rest. For example, a Comment reply that names no findings or filter still gets the `Post which` pick. A Comment reply never approves a post on its own. The draft preview and the approval step still run. If the free text names no mode and gives no per-finding dispositions, or the mode is unclear, treat it as `show`.

  **Per-finding dispositions.** The user may answer through "Other" with free text about individual findings instead of a mode. Examples are "that one is intended", "no follow-up on the second", or "don't change those". Treat such a reply as dispositions, not as `show`. Map each one to a finding from the findings block and to one of four outcomes: dismiss, accept as intended, defer, or fix. If a disposition does not clearly match one finding, ask about that one only. Collect every disposition in the reply first. Then apply them all in one pass. Remove dismissed and accepted-as-intended findings from the Step 5 tasks array at `<scratchpad>/pr-review-tasks.json`. Keep deferred findings and note the deferral in their `description`. Keep fix findings unchanged. Rebuild the task file once with the Step 5 envelope command and the same output path. Do not rebuild it per disposition. Re-print the updated findings block, then ask the `Next` question again. If the same reply also names a mode, apply the dispositions first and act on that mode without asking again.

**Never run fixes in this session.** A review fills most of the context window. Every mode ends with the new-session handoff block below. Do not invoke `dispatch-tasks`, `build-code`, or any fix work inline. Do not ask a follow-up question after the handoff.

### New-session handoff block (every mode)

Resolve the absolute task file path with `realpath docs/tasks/<filename>`. Print this block as the last output of the skill, after any mode-specific output:

````
task_file_path: docs/tasks/<filename>

Context is spent. Start a new session to act on the findings.
Task file:
```
<absolute task file path>
```
In the new session, run:
```
/dispatch-tasks <absolute task file path>
```
````

Use the absolute path in both fences, so the user can paste it into a session started from any directory.

### `comment` mode

Post the findings the user picks as one PR review, with an inline comment on each finding's line. Requires a PR to exist (from Step 1).

**Posting is a hard HITL gate.** Choosing `Comment` or passing `--comment` only starts this flow. It never approves a post. Nothing reaches GitHub until the user picks the findings, sees every draft, and approves in a new message.

**1. Pick findings.** Ask with `AskUserQuestion` (single question, header `Post which`):
- `Bugs + risks (Recommended)`
- `Bugs + risks + questions`
- `Everything` (adds nits and praise)

The user can also answer with finding numbers from the findings block via "Other". They can also give a severity or category filter, such as "risks only", "bugs only", or "security only". Apply a filter exactly as stated. For example, "risks only" picks `risk` findings and leaves out bugs, questions, and nits. A filter only picks findings. The draft preview and approval steps still run. If the question times out, is dismissed, or the answer is unclear, do not post. Fall through to `show` mode.

**2. Draft and preview.** Write only the picked findings to the JSON below. Keep pre-existing findings (see the Step 3 scope rule) apart from in-PR findings. Never append a pre-existing concern to an in-PR finding's body. Leave pre-existing findings out of the drafts by default, and list them below the preview as not posted. If the user asks to post one, draft it as its own entry and say in its body that the problem predates this PR. Then print every draft verbatim as `<file>:<line>` followed by its full `body`, and end with a count (`N comments will post to PR #<number>`). Ask the user to reply `post` to send, name changes, or `cancel`. End your turn here.

**3. Approve.** Post only when the user's next message explicitly approves (`post`, `yes`, `send`). If they ask for changes, edit the JSON, re-print the full preview, and wait again. The user may also add an item at this point. It might be a finding from the findings block that the pick left out, such as an extra nit. It might also be a new comment that is not in the findings at all. Treat either as a change. For a finding from the block, add its entry to the JSON with the same label and voice rules as the others. For a new comment, write the user's point in the Step 1a voice, anchored to the file and line they name. Ask for the line if they name none. Then re-print the full preview with the updated count and wait again. Do not post in the same turn as an addition, even if the reply also says `post`, because the new draft has not been shown yet. On `cancel` or any other reply, do not post. Fall through to `show` mode.

Write a JSON array to `/tmp/pr-review-comments.json` with the Write tool. Add one entry per picked finding, each anchored to its own line:

```json
[
  {"file": "src/foo.ts", "line": 42, "body": "risk: <description>\n\n<suggested_fix>"},
  {"file": "src/bar.ts", "line": 7, "body": "<praise, no label>"}
]
```

Posted bodies use a plain-text label (`bug:`, `risk:`, `q:`, `nit -`). Praise has no label. Never post the severity emoji, finding counts, or the verdict. Those are for the in-session output only. Drop praise with `line: 0` rather than fold it into a summary.

Write each `body` in the Step 1a voice. After approval, post with no `--summary`:

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/egress/post-pr-review.py \
  --pr <number> \
  --findings /tmp/pr-review-comments.json
```

The script checks each line against the PR diff. It moves `line: 0` findings and findings outside the diff into the review summary body. This avoids a 422 that would reject the whole review. On non-zero exit, STOP and report stderr. Then check `gh api repos/<owner>/<repo>/pulls/<number>/reviews` for a review that landed anyway. Never re-run the script. On success, relay the `inline: N  folded: M` line and the review URL. Then print the handoff block.

### `fix` mode

Before the handoff, ask for fix scope with `AskUserQuestion` (single question, header `Fix scope`):
- `Bugs + risks (Recommended)`
- `Bugs + risks + questions`
- `Everything` (adds nits)

The user can also name findings by number from the findings block via "Other". They can also give a severity or category filter, such as "risks only", "bugs only", or "security only". Apply a filter exactly as stated. For example, "risks only" keeps `risk` findings and leaves out bugs. A free-text answer to the `Next` question can name Fix with a filter, such as "fix the risks only". That answer selects `fix` mode with that filter as the scope, so skip this question. If the question times out, is dismissed, or the answer is unclear, use bugs + risks. Skip the question when the caller is `sprout-seed`, and keep the task file as written.

Rewrite `<scratchpad>/pr-review-tasks.json` so it holds only the in-scope findings. Drop praise entries in every scope. Rebuild the task file once with the Step 5 envelope command and the same output path. Do not add out-of-scope findings back later.

Then print the handoff block. Do not invoke `dispatch-tasks` here. The user runs it in the new session.

### `show` mode

Print the handoff block. Take no further action.

<!-- attribution-capture:start -->
Read and execute `~/.dotfiles/claude-code-shared/resources/attribution-capture.md`.
<!-- attribution-capture:end -->

<!-- learning-capture:start -->
Read and execute `~/.dotfiles/claude-code-shared/resources/learning-capture.md`.
This skill's slug is `pr-code-review`.
<!-- skill-done: pr-code-review -->
  - `/dispatch-tasks` — start a new session and pass it the absolute task file path to fix the findings
<!-- learning-capture:end -->
