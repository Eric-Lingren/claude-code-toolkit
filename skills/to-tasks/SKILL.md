---
name: to-tasks
description: Break a seed or PRD into independently-grabbable tasks using tracer-bullet vertical slices, then write a JSON task file to docs/tasks/. Use when user wants to convert a seed file or PRD into AI-ready tasks.
model: sonnet
effort: high
invokedBy: human
---

# To Tasks

Break a seed file or PRD into independently-grabbable tasks using vertical slices (tracer bullets) and write the result as a JSON file to `docs/tasks/`.

## Contract

**Consumes:** seed file OR HTML PRD — see `contracts/seed-contract.md` (schema_version: `"4"`)
**Produces:** task file — see `contracts/task-contract.md` (schema_version: `"2"`)

When input is a seed file (`.json`), apply Step-0a directly. When input is an HTML PRD (`.html` or `.md`), run `scripts/extract-prd-json.sh <path>` first to extract the embedded seed JSON, then apply Step-0a on the extracted JSON.

**Step-0a — validate seed input before processing:**
```bash
bash ~/.dotfiles/claude-code-shared/scripts/shared/validate-schema.sh \
  --instance ~/.dotfiles/claude-code-shared/contracts/seed-schema.json \
  <seed-path-or-extracted-json>
```

Gate is deterministic:
- Exit 0: proceed.
- Non-zero exit: STOP. Report the stderr output to the user verbatim. Do not process the seed.
- If validate-schema.sh itself errors or is not found: STOP. Report the error to the user. Do not improvise alternate validation.

**Step-0b — validate task output after writing:**
```bash
bash ~/.dotfiles/claude-code-shared/scripts/shared/validate-schema.sh \
  --instance ~/.dotfiles/claude-code-shared/contracts/task-schema.json \
  <output-path>
```
On non-zero exit: STOP. Report stderr to the user. Do not write the file.

## Process

### 1. Locate the source artifact

If a path argument was passed (e.g. `/to-tasks docs/seeds/20260602-1234-my-feature.json`), use it directly — skip discovery.

Otherwise, list all available source files and ask the user to choose. Never auto-pick. For any directory listing in this skill (here, and when checking `docs/tasks/` for an existing slug in step 6), use `command ls` or a glob instead of bare `ls`. A shell alias for `ls` can change its flags and break the listing. To check whether a single file exists, use `test -f <path>` instead of `ls`. This applies, for example, to the step 6 check that the envelope file exists at the output path. When any step in this skill changes an existing file in place, use the Edit tool. Do not use a stream editor with an in-place flag (for example `sed -i`), because destructive-command hooks may block it.
Get the list by running `bash ~/.dotfiles/claude-code-shared/skills/to-tasks/scripts/list-source-artifacts.sh` from the repo root. It lists these files:
- `docs/prd/*.html` and `docs/prd/*.md`: HTML and markdown PRDs
- `docs/seeds/*.json`: seed files from `/to-seed`

The script prints nothing for a directory that is missing or empty, and it does not fail. Do not glob these directories yourself (for example `ls docs/prd/*.html`). Under zsh, a glob that matches nothing aborts the command with `no matches found`, and either directory may be absent on the current branch. If the script is not found, stop and tell the user. Do not fall back to a raw glob.

Show all files the script prints as a numbered list. If it prints nothing, follow the no-artifacts steps below. After switching branches there, run the script again to re-list.

Route the path through resolve-ref.sh before reading (see `resources/resolve-ref-pattern.md`): Run `bash ~/.dotfiles/claude-code-shared/scripts/scaffolding/resolve-ref.sh $(basename <path>)`. On archive hit (output starts with `ARCHIVE:`), use the extracted content in place of the file. On not-found (exit non-zero), surface the diagnostic and ask "Continue anyway?" — bypass rebuilds context from conversation.

Run `~/.dotfiles/claude-code-shared/skills/to-tasks/scripts/extract-prd-json.sh <path>` on the selected file to extract and validate the JSON. Use that output as the primary source. Do NOT use inline python or other ad-hoc extraction. The script handles `.html`, `.md`, and `.json` files.

If neither `docs/prd/` nor `docs/seeds/` exists or both are empty on the current branch:
- Run `git branch --list "spike/*" "feat/*" "fix/*"` to check for work branches.
- If work branches exist, tell the user: "No source artifacts found on this branch. These work branches exist:" and list them. Ask if they want to switch to one.
- If the user picks a branch, run `git switch {branch-name}` and re-list both directories.
- If no work branches exist either, tell the user to run `/to-seed` or `/to-spec` first.

**Draft seeds (open threads):** If the source is a seed JSON, read its `status` field. If `status` is `"draft"` (open_threads non-empty), do not generate tasks yet. Do not refuse with a bare error either. Offer to resolve the threads first:

1. Show each open thread with its id and text.
2. For each thread, look for an answer in sources you can read. These include the code, linked or sibling PRs, linked issues, and docs the seed cites. If you find one, show the proposed resolution and cite its source.
3. For each thread, ask the user to pick one option:
   - **Resolve now:** accept the proposed resolution, or give a different one.
   - **Out of scope:** the thread does not block this breakdown (for example, a question scoped to a later PR).
   - **Stop:** end this run and resolve the thread in a separate session.
4. If every thread is resolved or marked out of scope, write the outcomes to a handoff and run `/to-seed <handoff-path>` to merge them into the seed. Then restart from step 1 on the updated seed. Do not edit the seed's `status` or `open_threads` by hand.
5. If any thread stays unresolved, or the user picks Stop, show the error below and stop:

```
ERROR: This seed is in draft status — open_threads is non-empty.
Open threads: [<list them>]

to-tasks does not generate tasks from a draft seed. All judgment threads must be
resolved before task generation. Run /to-seed <handoff-path> to merge resolutions,
or run /grill-me to resolve the threads in a new session.
```

In that case, do not generate any tasks.

If the user later resolves or waives a remaining thread in this session (for example, "treat it as resolved" or "ignore that thread"), treat that as a step 3 answer for the thread. Then follow step 4: write the outcome to a handoff and run `/to-seed <handoff-path>` so it disposes the thread and re-derives `status`. Never hand-edit the seed to move a thread into `disposed_threads` or to set `status` to `"ready"`, even when the user asks you to proceed.

**Quality-gate override for degraded seeds (v4 only):** After confirming `status` is `"ready"`, check whether `schema_version` is `"4"`. If it is, read the `verification` field. If `verification.status` is `"degraded"`, show the following and ask the user to confirm (one-click confirm, not a type-confirm):

```
Quality gate: this seed has verification.status: 'degraded'.
The adversary panel did not complete — one or more persona or judge agents failed
during the to-seed verification stage.

Generating tasks from an unverified seed carries risk: fabrications or omissions
in the seed may not have been caught.

Confirm to override this gate and generate tasks anyway, or cancel to re-run /to-seed.
```

- If the user confirms: proceed. Record the override in the tasks artifact as `gate_override: {gate: "quality", reason: "user confirmed override of degraded verification.status", confirmed_at: "<ISO 8601 timestamp>"}`. **Do not flip the seed's verification.status to 'verified'.** The seed stays honestly degraded.
- If the user cancels: stop. Do not generate any tasks.

**Note:** a sanctioned override never launders the seed. The seed's `verification.status` field must not be changed to `"verified"` as a side effect of generating tasks.

**Structural-gate override for schema-invalid seeds:** If Step-0a exits non-zero (schema validation failed), show the exact validation errors from stderr, then ask the user to type-confirm to override:

```
Structural gate: seed schema validation failed.
Errors:
  <exact stderr output from validate-schema.sh>

Type "override" to generate tasks anyway (risky — schema errors may cause downstream failures),
or press Enter to cancel.
```

- If the user types "override": proceed. Record the override as `gate_override: {gate: "structural", reason: "user typed override despite schema validation errors: <first error line>", confirmed_at: "<ISO 8601 timestamp>"}`.
- If the user does not type "override": stop.

Seeds with `verification.status: "verified"` proceed normally with no gate prompt.
Seeds without a `verification` field (schema_version "3" and earlier) proceed without this check for backward compatibility.

Record the source type and path for provenance stamping:
- Seed JSON file → `source = {"type": "seed", "ref": "<file-path>"}`
- HTML/MD PRD file → `source = {"type": "prd", "ref": "<file-path>"}`

**Pre-flight: fire context-loader now, in parallel with any remaining step-1 gate checks.**
Spawn the `context-loader` agent (`subagent_type: context-loader`, repo root as working directory) immediately after the source file is confirmed. Do not wait for it — continue with any step-1 quality-gate or schema-gate prompts while it runs. Collect the result at the start of step 3.

### 2. Load project context

Context-loader was pre-fired in step 1. Collect its result here if not yet complete. It returns `vocabulary` (domain terms, inlined) and `adrs` (one-line decisions + paths). Use `vocabulary` terms in task titles and descriptions. If the payload's `missing` list is non-empty, proceed with terms from the conversation context.

### 2a. Verify seed premises against the code

Run this step before drafting slices and before asking the user any question about the work. Check each factual claim the source artifact makes about existing code. This includes current behavior, guards or checks it says are missing, and hooks, props, or callbacks it assumes a component exposes. Do not carry a seed assumption forward unchecked.

- Read the cited file, or locate the code if no path is given. Confirm or correct the claim, and note the file and line that settles it.
- When you need several files at once (cited code files, context docs, or other source files besides the seed, which goes through `extract-prd-json.sh`), read them with the Read tool. Make the independent reads as parallel calls in one message. Do not batch them into one Bash call with `echo` separators. If a batched Bash read cannot be avoided, quote every separator (for example `echo '=====X'`). In zsh, an unquoted word that starts with `=` is expanded as a command lookup, and the error aborts the whole call.
- To search the code, for example to find where a symbol is defined or used across several directories, prefer the Grep and Glob tools over `grep` or `find` in Bash. Safety hooks scan the full text of every Bash command, and that includes read-only searches. A directory path or a quoted search pattern can match a hook's trigger pattern and block the whole call. If a Bash search is blocked, run the same search with the Grep tool. Do not retry the blocked command unchanged.
- If a claim is false, do not use it in a task or a question. Correct it in the affected slice. If the correction changes what gets built (the real behavior differs from what a seed decision assumed), show the user what the code says and ask them to re-decide before drafting that slice.
- If a change the seed plans already exists in the code, drop it from the slices and say why.
- A claim that code is untested or lacks test coverage is a factual claim too, so verify it before you draft a test-writing task. Search the test files for test names and the behaviors under test, not only for error or message strings. Tests often assert a behavior without quoting its message. If matching tests exist, or you cannot confirm the gap, scope the task as audit-and-fill: review the existing tests and add only the missing cases. Do not write the task as if no tests exist. Run this check before you create any task that writes tests for a claimed gap. This includes a task you draft after this step and a gap that someone states in conversation instead of in the source artifact.
- List any files or components the work must touch that the seed does not name, such as a shared component that needs a new hook or prop. Add them to the slices that depend on them.
- If the source artifact makes no claims about existing code, skip this step.

### 3. Draft vertical slices

Break the PRD into **tracer bullet** tasks. Each task is a thin vertical slice that cuts through ALL integration layers end-to-end, NOT a horizontal slice of one layer.

Slices may be **HITL** (requires a keyboard action the AI cannot perform AFK — e.g. enable a feature flag, add a credential to a secrets manager, configure DNS, seed production data, click a third-party dashboard button) or **AFK** (can be implemented and merged without human interaction). Prefer AFK over HITL where possible.

**HITL means hands-only.** Decisions that change what gets built are resolved in the grill and become `decisions[]` in the seed — they never become tasks. A task that says "decide the architecture" or "design review" is NOT a valid HITL task.

<vertical-slice-rules>
- Each slice delivers a narrow but COMPLETE path through every layer (schema, API, UI, tests)
- A completed slice is demoable or verifiable on its own
- Prefer many thin slices over few thick ones
- Every slice MUST include tests, whether it is new code, a refactor, or a move
  - **Exception: infra slices where the user forbids new test files.** If the user's standing feedback memory forbids writing test files for shared tooling or infra work (scripts, skills, agents, contracts, config), do not author new test files for those slices. Use existing verification commands as the slice's acceptance criteria instead. Examples: a registry or schema validator script, a `grep` check that a pattern is present or absent, or a file or entry count. Each criterion must name the exact command and its expected result. Also add one explicit acceptance criterion stating that the slice adds no test files. The user's memory wins over this rule.
- For refactoring slices: the description must state that characterization tests for existing behavior are written BEFORE any restructuring begins. If the code being refactored has no test coverage, the first step is capturing current behavior in tests. Then refactor while keeping tests green.
- **out_of_scope guard:** If the PRD has an `out_of_scope[]` field, read it. Never generate a task slice for any item listed there — skip it silently. The rationale in each out_of_scope entry is negative context: use it to avoid accidentally implementing a rejected thing under a different name.
- **Predecessor scaffold guard:** If a slice references a component, symbol, or wrapper as already present from a prior task, check that task's `status`. It counts as present only when its status is `"done"`. Otherwise, either add the prior task's ID to this slice's `blocked_by` (when it is in the same task file) or copy the full spec for that symbol (including required wrappers, providers, and props) into this slice's `acceptance_criteria` as if it does not exist yet. Never assume an unfinished upstream task delivered its full spec.
- **blocked_by lookup:** `blocked_by` holds task IDs (`T-XXXX`). While drafting, give each task a stable key (for example a short slug), and find each dependency's ID through that key. If a script assembles the tasks, have it map keys to IDs. Never fill `blocked_by` by counting a task's position in the list by hand. Hand-counted positions cause off-by-one errors that point a task at the wrong dependency.
</vertical-slice-rules>

#### browser_verify field (Check Spec)

For user-facing feature and fix tasks (route or UI changes), author a full Check Spec into `browser_verify`. Schema: `~/.dotfiles/claude-code-shared/contracts/task-schema.json`. Full field reference: `contracts/task-contract.md`.

**Omit `browser_verify` entirely** (never set to `null`) for backend, config, refactor, infra, or any task with no user-visible route change. E2e-authoring tasks from `to-e2e-tasks` must **never** carry `browser_verify`.

**How to author the Check Spec:**

1. **`role`** — derive from the task context. Default to the first Role declared in the repo's Auth Profile (from `resources/repo-policy.json`). Use the role that most naturally sees the feature (e.g. `"firm"` for firm-facing routes, `"admin"` for admin panel, `"anonymous"` for public pages).

2. **`viewports`** — omit unless the task specifically targets a viewport (e.g. a mobile layout fix). When omitted, the runner uses the repo defaults from `repo-policy.json`. Viewport names must match entries declared in that config (typically `"desktop"` and `"mobile"`).

3. **`steps`** — write an ordered sequence that exercises the route. Always start with a `goto` to the route. Add a `waitFor` for `networkidle` after navigation. Add `capture` steps at key visual states (initial load, after interaction). Use `click`/`fill` steps to reach non-trivial states. Use `expect` steps to assert critical functional invariants.

   Dynamic route segments: write `:param` placeholders (e.g. `/firms/:firmSlug/dashboard`). Never invent a concrete slug — a made-up value navigates to a 404.

   **Resolving a component to its route.** When a task names a component instead of a route, find the route before writing `goto`:
   1. Search the repo for files that import the component (for example `git grep -l "<ComponentName>"`). Quote every glob pattern you pass to a search command (for example `grep -rl --include='*.tsx' "<ComponentName>" .`). An unquoted glob that matches no file makes zsh stop with an error before the command runs.
   2. Repeat the search on each importer until you reach a route file. That is a file under the framework's routes directory (such as `pages/` or `app/`) or an entry in a router config file. In a monorepo the routes directory often sits inside an app package rather than at the repo root. For a Next.js pages router, look for `<web-package>/pages/`. For a Next.js app router, look for `<web-package>/app/`. A nested route file such as `<web-package>/pages/a/[id]/b.tsx` maps to `/a/:id/b`.
   3. Turn the route file path into a URL. Drop the routes-directory prefix and the file extension. Drop a trailing `index` or `page` segment. Turn bracketed segments (`[param]`) into `:param` placeholders.
   4. If more than one route renders the component, use the one the task describes and note the choice in the task. If no route renders it, ask the user. Do not guess.

4. **`masks`** — add CSS selector strings for any dynamic regions that will differ between Baseline and Candidate for non-semantic reasons: timestamps, user names, avatars, live counters, chart data that changes per-run. Use specific selectors. Example: `[".last-login", "[data-testid='chart-canvas']"]`.

5. **`expected_visual_change`** — set to `"none"` for non-visual tasks (backend wiring, performance, bug fixes with no layout change). Set to a brief description of the intended change for visual tasks (e.g. `"New notification preferences section added to settings panel"`). The visual-judge uses this to confirm the actual delta matches intent.

**Minimal example (non-visual task):**

```json
"browser_verify": {
  "role": "firm",
  "steps": [
    {"type": "goto",    "url": "/dashboard"},
    {"type": "waitFor", "condition": "networkidle"},
    {"type": "capture", "name": "dashboard"}
  ],
  "masks": [".last-login-timestamp"],
  "expected_visual_change": "none"
}
```

**Example with interaction (visual task):**

```json
"browser_verify": {
  "role": "firm",
  "viewports": ["desktop", "mobile"],
  "steps": [
    {"type": "goto",    "url": "/settings/notifications"},
    {"type": "waitFor", "condition": "networkidle"},
    {"type": "capture", "name": "settings-initial"},
    {"type": "click",   "locator": "role=button[name=\"Save preferences\"]"},
    {"type": "waitFor", "condition": ".toast-success"},
    {"type": "expect",  "locator": "text=Preferences saved", "assertion": "visible"},
    {"type": "capture", "name": "settings-saved"}
  ],
  "masks": [".user-avatar", ".timestamp"],
  "expected_visual_change": "New notification preferences section visible on the settings page"
}
```

#### Auth-gated routes

Before finalizing tasks for any auth-gated route, find out how the repo already provides auth state. Check in this order:

1. **Repo auth strategy.** Run `git remote get-url origin`, normalize it to `Org/Repo`, and look up that entry in `~/.dotfiles/claude-code-shared/resources/repo-policy.json`. If the entry has a `browser_auth` block (for example `strategy: "project_setup"`), the repo's own strategy owns auth state. `~/.dotfiles/claude-code-shared/scripts/build/browser-auth.py` builds or refreshes it from that block. Include `browser_verify` normally and do NOT add a Playwright auth-setup task. A missing or expired state file is handled by that strategy, not by a new task. If the strategy cannot produce state (for example it reports `SKIPPED`), surface that to the user instead of adding a task that conflicts with it. If `browser-auth.py ensure` exits non-zero with `SKIPPED: auth_expired`, the saved login could not be refreshed. Ask the user to re-authenticate through the repo's strategy, then re-run `ensure`. If they cannot re-authenticate now, keep `browser_verify` on the tasks and state in the task output that the auth-state check is unverified. Do not report the check as passed, and do not leave it silently inconclusive. If the auth call fails for any other reason (for example HTTP 403 for the chosen role), omit `browser_verify` from the affected tasks. State in the task output which role failed and the error it returned. Do not add a storageState setup task for this case.
2. **storageState file.** Only when the repo declares no auth strategy, check for a storageState file using the discovery order in `~/.dotfiles/claude-code-shared/resources/app-launch-detection.md` (step 3: storageState path).

- **storageState found**: include `browser_verify` normally. browser-checker loads the existing auth state.
- **storageState NOT found (and no repo auth strategy)**: do NOT omit `browser_verify`. Instead:
  1. Insert a prerequisite task titled "Generate Playwright auth state" (type: AFK) as the first task in the graph. Its description must specify: run headless login flow, save output to `playwright/.auth/user.json` via `page.context().storageState({ path })`.
  2. All auth-gated `browser_verify` tasks must list this setup task in their `blocked_by`.
  3. Note this during task output: "No storageState found. A setup task was added to generate auth state before browser verification can run."

Never skip `browser_verify` on an auth-gated route without first checking for storageState. "Route is auth-gated" is not a valid reason to omit verification.

### 3a. Capture deferred[] items as triage tasks

After emitting build tasks, scan `deferred[]` from the seed. If `deferred[]` is empty or absent, skip this section and produce no triage tasks.

For each item in `deferred[]`, emit one triage task:

- **title**: first sentence of `deferred.text`. The sentence ends at the first sentence-ending period (a `.` followed by whitespace), or at the end of the string. Ignore the periods in abbreviations such as `e.g.` and `i.e.`, even when whitespace follows them. A `.` inside a word, domain, filename, or code identifier (for example `example.com`, `notes.md`, `obj.method`, `v1.2`) does not end the sentence.
- **description**: full `deferred.text`. Append `deferred.context` on a new paragraph if present.
- **type**: `AFK` (triage tasks are routed mechanically, no keyboard action required)
- **task_type**: `triage`
- **domain**: resolve from `~/.dotfiles/claude-code-shared/resources/repo-policy.json` using the current repo. Run `git remote get-url origin`, normalize to `Org/Repo` format (strip protocol/host, remove `.git` suffix), look up the `domain` field on that entry. Default to `"personal"` if the repo is not found. Use this same remote-derived `Org/Repo` key for every other `repo-policy.json` lookup in this skill. That includes the Auth Profile role default for `browser_verify`, the `browser_auth` lookup under Auth-gated routes, and any `--repo` value passed to `browser-auth.py` (including the storageState discovery path). Resolve the key before calling `browser-auth.py`. Do not guess the org name from the repo name, a local directory, or a short alias. Policy keys use the full org name exactly as the remote reports it. If `git remote get-url origin` fails, report that instead of guessing a key.
- **deliverable**: classify by what the item produces. Use `"code"` when the item describes building, implementing, extending, or modifying software, skills, agents, scripts, adapters, schemas, or any other code artifact — even if the words "PR" or "code change" do not appear literally. Use `"non-code"` only for items that genuinely produce no code output: research, reading lists, process planning, documentation, or organizational notes.
- **acceptance_criteria**: a one-element array (the task schema requires an array): `["Item has been exported to its destination by export-tasks"]`.
- **blocked_by**: `[]` unless `deferred.context` explicitly names a dependency on a code task ID (`T-XXXX`) in the same file.
- **status**: `not_started`
- **branch**: `null`
- **pr**: `null`
- **seed_ref**: seed filename basename only (e.g. `20260606-1550-foo.json`, no directory prefix). Derive with `basename(seed_path)`.
- **task_ref**: output task file filename basename only (e.g. `20260606-1601-foo.json`, no directory prefix). Use the filename produced by `task-filename.sh` in step 6.

Omit `browser_verify` and `linear_url` for triage tasks. Do not emit triage tasks for items in `out_of_scope[]` or `disposed_threads[]`.

Append triage tasks after all build tasks in the `tasks[]` array.

### 3c. PR-feedback provenance → code + reply tasks

This section applies **only to PR-feedback seeds** — seeds that carry a `provenance` block (written by `/pr-revise`, schema in `contracts/seed-schema.json`). If the seed has no `provenance` field, skip this section entirely.

The provenance items already hold both halves of each thread's outcome: `fix` (the code scope) and `reply_body` (the drafted response). Do not re-derive or re-draft them. Copy them through.

For each entry in `provenance.items[]`, in order:

**If `fix` is non-null**, emit a paired `code` task and `reply` task:

- **code task**:
  - `task_type: "code"`, `type: "AFK"` (or `"HITL"` only if the fix needs a keyboard-only action)
  - `title`: short imperative derived from the fix scope
  - `description`: the item's `fix` framed as end-to-end behavior. For a refactor, state that characterization tests are written before restructuring.
  - `acceptance_criteria`: at least one test-related, derived from the fix
  - `blocked_by: []`, `status: "not_started"`, `branch: null`, `pr: null`, `commit: null`
  - `browser_verify`: include only if the fix changes a user-facing route (same rules as build slices); omit otherwise
- **reply task**:
  - `task_type: "reply"`, `type: "AFK"`
  - `title`: `Reply: <short thread descriptor>`
  - `description`: one line on what the reply conveys
  - `acceptance_criteria`: `["Reply posted under the originating thread", "Thread resolved"]`
  - `blocked_by`: `[<the paired code task id>]` — this is what lets relay cite the fixing commit
  - `status: "not_started"`, `branch: null`, `pr: null`
  - `reply_body`: the item's `reply_body`, **verbatim**
  - `reply_url`: the item's `reply_url`
  - `thread_id` + `thread_id_type`: the item's values, copied through
  - `original_comment_body`: copy from the item if present; omit if absent
  - `original_comment_author`: copy from the item if present; omit if absent
  - `thread_database_id`: copy from the item if present; omit if absent

**If `fix` is null**, emit a `reply` task only (no code task), with `blocked_by: []` and the reply fields above.

**If `resolve_only` is true** (pr-revise self-notes), emit the `code` task as above (when `fix` is non-null) plus a resolve-only `reply` task:
  - Same reply-task fields as above, except: omit `reply_body`, set `resolve_only: true`, title `Resolve: <short thread descriptor>`, and `acceptance_criteria: ["Thread resolved"]`
  - `blocked_by`: `[<the paired code task id>]`, or `[]` when `fix` is null

**If `thread_id` is null** (verification-report items), emit the `code` task only. No reply task.

**Splitting one item into several code tasks.** If one item's `fix` covers changes that can be built and verified separately (for example, unrelated files or layers), emit one `code` task per change instead of one combined task. Keep a `fix` that is one coherent change as a single task.
  - Each split task gets its own title, description, and test-related `acceptance_criteria` for its part of the fix.
  - If one split task depends on another, list the earlier task's ID in its `blocked_by`.
  - Emit only one `reply` task per thread. Its `blocked_by` lists the IDs of every split code task, so the reply is posted after the whole fix lands.

**PR description updates.** Feedback may ask for a change to the PR description, or a code fix may make the current description inaccurate. Handle both with one AFK `code` task per PR titled `Update PR description: <what changes>`. Do not fold the change into an unrelated code task, and do not skip it.
  - `description`: name the exact sections or lines to add, change, or remove.
  - `acceptance_criteria`: name the exact check, such as `gh pr view <number> --json body` showing the updated text. Add a criterion that no source files change.
  - `blocked_by`: the IDs of every code task whose change the new description reports, or `[]` if it reports none.
  - If the request came from a thread, pair it with a `reply` task under the normal rules above, blocked by this task.

Assign IDs from `next-task-id.sh` (step 4). Append these tasks to `tasks[]` after the build slices. Never put `browser_verify` on a reply task.

**Dependency order overrides provenance order.** By default, emit tasks in provenance order. If a later item's fix is a prerequisite for an earlier item's fix (for example, a rename that another fix builds on), emit the prerequisite's code task first. Then list its ID in the `blocked_by` of the task that depends on it. Base each `blocked_by` edge on the stated relationship between the two items, not on their position in the list. If you build the tasks with the step 6 script, loop over the item indexes in this dependency order.

### 3b. Infer follow-ups from the source artifact

A follow-up is a piece of **irreducible human-in-the-loop work that finalizes the built scope and that the AI cannot perform at all**. At to-tasks time (before any task runs) this means exactly one category:

- **Known HITL actions** surfaced in the source artifact that must happen for the built scope to ship — e.g. run a production database migration, add an env key in the Cloudflare dashboard, provision a secret in a secrets manager, click a DNS record in a registrar UI, flip a third-party dashboard toggle, seed production data.

That is the only follow-up category to-tasks emits. A second category — **discovered** AFK/HITL work uncovered as a real limitation while tasks execute (an unknown that needs additional work) — is appended later by build-code/debug with `source: "discovered"`. Do NOT try to predict discovered work here.

**Hard exclusions — never emit a follow-up for any of these**, even if the source artifact mentions them. They are part of the natural workflow and happen inside task execution or normal review:
- testing, running the test suite, manual testing, QA, verification, "confirm it works", smoke checks
- code review, cleanup, removing instrumentation, post-mortems, "finalize", "wrap up"
- anything the AI can do itself AFK
- anything already covered by a task's own acceptance criteria

Gut check before adding an item: *if a human did not physically do this on a keyboard, would the shipped scope be broken or incomplete?* If no, it is not a follow-up. If it is just prudent hygiene that should be done anyway, it is not a follow-up.

If the source artifact surfaces no known HITL action, emit an empty `follow_ups: []`. An empty list is the correct and common result — do not manufacture busywork to fill it.

Draft a `follow_ups` list. Each item has:
- **title**: what needs doing
- **steps**: ordered, specific instructions. Each step must include the exact command, exact SQL, exact config key, or exact dashboard click path. Never write a step that says "update X" or "add Y" without specifying where and how.
- **trigger_task**: which task ID creates the need, or `null` if general
- **source**: `"planned"`

Check `~/.dotfiles/claude-code-shared/resources/hitl-steps-runbooks.md` for existing runbooks that match. Use runbook steps when available. Run the runbook's `Enrichment:` instructions to gather project-specific values from the codebase. Fill placeholders with concrete values.

### 3d. Non-repo deliverables

Some seeds produce outputs that do not belong in the repo's commits. Examples are local helper scripts kept out of version control, and docs written to an external tool such as a Notion page. Before you write the envelope, check each slice's deliverable. Decide on purpose how to handle any output that is not tracked repo code. Do not improvise this during the build.

- **When to pass `--local-only`:** Pass `--local-only` to `create-task-envelope.py` in step 6 when no task in the file produces a change meant to be committed, pushed, or opened as a PR. That flag sets `local_only: true`, so the build skips push and PR. If the file mixes committed code with non-repo outputs, do not pass the flag. Keep the non-repo outputs out of commits with the location rule below.
- **Where to store untracked outputs:** Put local-only files in a directory the repo already ignores, such as a gitignored `.claude/` subdirectory. Confirm the path is ignored with `git check-ignore <path>` before you name it in a task. If no ignored directory fits, ask the user where the files should live. Do not add a `.gitignore` entry without asking. Name the exact path in the task's `description` and `acceptance_criteria`, and add a criterion that `git status --porcelain` shows no change for that path.
- **External docs (for example Notion pages):** Write each doc as its own task. Make it AFK when the session can write the doc through a connector, and HITL only when a person must do a keyboard action, such as granting access. The `description` names the destination (workspace, parent page, or database) and the page title. The `acceptance_criteria` name a concrete check, such as fetching the page by title and confirming the required sections exist. Add a criterion that no repo files change.
- State the chosen handling in the closing message after the `docs created here` line: whether the file is local-only, and where untracked outputs go.

### 4. Determine the next task ID

Run `~/.dotfiles/claude-code-shared/scripts/scaffolding/next-task-id.sh docs/tasks/` to get the next available ID. The script scans all JSON files in the directory and returns the next globally unique ID.

### 5. Derive branch name

Always use `strategy: "single"`. Never ask the user to choose between single and per-task.

First check the current branch with `git branch --show-current`. If it is not `main`, `master`, or the repo's default branch, and its name follows the prefix convention in `~/.dotfiles/claude-code-shared/resources/branching-strategy.md` (for example `feat/`, `fix/`, or `spike/`), use it without asking. A worktree branch created for this work is the common case. State it in prose and continue: "Branch: <name> (current branch). Reply with a different name to override." Do not suggest renaming it.

Otherwise, ask only: "Branch name?" Use the naming conventions in `~/.dotfiles/claude-code-shared/resources/branching-strategy.md` to suggest a default (derive from current branch prefix + slug). User can accept or override.

If you use AskUserQuestion here, every question needs at least 2 distinct options. Never call it with a single option.

**PR-feedback seeds:** `provenance.head_branch` fixes the branch. The fixes land on the existing PR branch so build-code's push updates that PR (and its commit is what relay cites). Do not ask. State it in prose and continue: "Branch: <name> (from PR provenance). Reply with a different name to override."

Record in the JSON: `{"strategy": "single", "branch": "{confirmed-name}"}`.

### 6. Write the JSON file

Derive the slug from the source artifact filename by stripping the leading timestamp prefix and extension (e.g. `20260511-1423-user-auth-flow.json` → slug `user-auth-flow`). The timestamp prefix format is `YYYYMMDD-HHMM-`.

Run `~/.dotfiles/claude-code-shared/scripts/scaffolding/task-filename.sh <slug>` to generate the filename.

If a file for this slug already exists (any prefix), ask the user whether to:
- **Overwrite** — replace the file entirely with the new breakdown (re-scan all other files to find the next task ID, excluding this file; keep the existing filename prefix)
- **Merge** — keep existing task statuses/PRs and add/update task definitions (new tasks continue from the current global max; keep the existing filename prefix)

Read the canonical schema for task entry shape:
```bash
cat ~/.dotfiles/claude-code-shared/contracts/task-schema.json
```
Use that schema exactly for task entries. Do not guess field names or structure. The task item shape is at `properties.tasks.items` in `task-schema.json`. The file has no `$defs` block of its own, so do not look for the task item shape under `$defs`.

**PR-feedback code and reply tasks (section 3c).** For a seed with a `provenance` block, build the code tasks and the reply tasks with one Python script, not inline `jq`. In Python, task text stays in ordinary strings, so quotes, backticks, and globs need no escaping. Write the script to the scratchpad with the Write tool (see below), then run it as its own Bash call. Start from this template and fill in `drafts` and `reply_drafts` by hand. The script copies `reply_body`, `reply_url`, and the thread fields from provenance, so do not retype them. Check every field against `task-schema.json`, and add any required field that the template lacks. If a `drafts` or `reply_drafts` entry is missing, the script raises a KeyError, so no fix or thread is skipped silently.

```python
import json, sys

# Usage: python3 build_pr_tasks.py <seed.json> <first-id-from-next-task-id.sh> <out.json>
seed_path, first_id, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
with open(seed_path) as f:
    items = json.load(f)["provenance"]["items"]

# One entry per provenance item whose fix is non-null, keyed by item index.
# To split one fix into several code tasks, list several drafts under its index.
drafts = {
    0: [{"title": "<short imperative from the fix scope>",
         "description": "<the fix, framed as end-to-end behavior>",
         "acceptance_criteria": ["<test-related criterion>"]}],
}

# One entry per provenance item whose thread_id is non-null, keyed by item index.
reply_drafts = {
    0: {"descriptor": "<short thread descriptor>",
        "description": "<one line on what the reply conveys>"},
}

num = int(first_id.removeprefix("T-"))
tasks = []      # put build slices here first, if any
code_ids = {}   # item index -> code task IDs, for reply-task blocked_by
for i, item in enumerate(items):
    code_ids[i] = []
    if item.get("fix") is not None:
        for d in drafts[i]:
            task_id = f"T-{num:04d}"
            num += 1
            tasks.append({
                "id": task_id,
                "task_type": "code",
                "type": "AFK",
                "title": d["title"],
                "description": d["description"],
                "acceptance_criteria": d["acceptance_criteria"],
                "blocked_by": d.get("blocked_by", []),
                "status": "not_started",
                "branch": None,
                "pr": None,
                "commit": None,
            })
            code_ids[i].append(task_id)

    if item.get("thread_id") is None:
        continue  # verification-report item: code task only, no reply
    r = reply_drafts[i]
    reply = {
        "id": f"T-{num:04d}",
        "task_type": "reply",
        "type": "AFK",
        "description": r["description"],
        "blocked_by": code_ids[i],  # every code task for this thread
        "status": "not_started",
        "branch": None,
        "pr": None,
        "reply_url": item["reply_url"],
        "thread_id": item["thread_id"],
        "thread_id_type": item["thread_id_type"],
    }
    num += 1
    if item.get("resolve_only"):
        reply["title"] = f"Resolve: {r['descriptor']}"
        reply["resolve_only"] = True
        reply["acceptance_criteria"] = ["Thread resolved"]
    else:
        reply["title"] = f"Reply: {r['descriptor']}"
        reply["reply_body"] = item["reply_body"]  # verbatim from provenance
        reply["acceptance_criteria"] = ["Reply posted under the originating thread", "Thread resolved"]
    for key in ("original_comment_body", "original_comment_author", "thread_database_id"):
        if item.get(key) is not None:
            reply[key] = item[key]
    tasks.append(reply)

with open(out_path, "w") as f:
    json.dump(tasks, f, indent=2)
```

Write the temp files to the session scratchpad directory, not `/tmp`. Below, `<scratchpad>` means that directory. If the session provides no scratchpad directory, create a fresh one with `mktemp -d` and use that path. Use the Write tool to write the tasks array to `<scratchpad>/to-tasks-tasks.json`. Every Write call passes only the parameters the Write tool declares. Do not add parameters that belong to another tool, such as a Bash `command` field, even with an empty value. If a tool call is rejected because its parameters fail schema validation, treat it as a slip. Fix the parameters and retry the same call once. Do not switch to a different approach, such as a Bash heredoc. If there are follow_ups, write that array to `<scratchpad>/to-tasks-followups.json` the same way. Do not write task JSON through Bash heredocs, `echo`, or inline `python3 -c`. Task content often holds strings that project hooks block inside Bash commands, such as SQL verbs or test-runner names. It also often holds backticks, code snippets, and glob characters. In an unquoted heredoc or `echo`, the shell tries to run or expand them, and the file may never be written. The same rule applies to any helper script you generate to build the tasks array (for example a Python script that assembles the task JSON). It also applies to any other prose-heavy file this skill writes. Hooks scan the full text of a Bash command for trigger words, so a word in task prose inside a heredoc can block the whole call. Create the file with the Write tool. If it is a script, run it as a separate plain Bash call. Do not create or run it through a heredoc. Do not combine a long heredoc with command substitution (`$(...)`) in one Bash call, because safety hooks can block that pattern as a false positive.

**Pre-write dependency check.** Before you build the envelope, review every `blocked_by` edge in `<scratchpad>/to-tasks-tasks.json`. Print one line for each task that has a non-empty `blocked_by`. The line gives the task's ID and title, then the ID and title of each blocker. For example: `T-0005 Trim redundant tests -> blocked by T-0003 Fix keyboard-dismiss test`. Check each line against the relationship the source artifact states between the two items. The blocker must deliver something the task needs. Every blocker ID must exist in the file. If an edge points at the wrong task, fix it in the scratchpad tasks file with the Edit tool before you continue. Do not write the envelope first and patch it afterward.

Then call `create-task-envelope.py` to build the validated envelope. Set `source.ref` to the seed filename basename only (e.g. `"20260606-1550-foo.json"`), not a relative or absolute path:

```bash
# Temp files were already written to the scratchpad with the Write tool (see above)

# Build the envelope (validates against task-schema.json automatically)
python3 ~/.dotfiles/claude-code-shared/scripts/scaffolding/create-task-envelope.py \
  --producer to-tasks \
  --source-type <seed|prd> \
  --source-ref "<basename>" \
  --strategy single \
  --branch "<confirmed-branch-name>" \
  --tasks-file <scratchpad>/to-tasks-tasks.json \
  --follow-ups-file <scratchpad>/to-tasks-followups.json \
  --output "docs/tasks/<filename>"
```

On non-zero exit: STOP. Report stderr to the user.

Run the envelope build as its own Bash call. Do not chain any other command onto it with `&&`, `;`, or a pipe. If a hook blocks a chained cleanup step, the envelope write is blocked with it. This skill does not delete the temp files. Leave them in the scratchpad. Do not add any file-removal command (`rm` in any form) to the envelope command or run one afterward. This includes `rm` with a target built from a shell variable (for example `rm $DIR/file` or `rm "$DIR"/*`). Safety checks block a variable-expanded removal target, and the block takes the whole command with it. Never pass the force flag to `rm` (for example `rm -f` or `rm -rf`) anywhere in this skill. Destructive-command hooks block a compound command that contains a removal, and that stops the envelope write too. If a removal command is blocked anyway, treat the block as non-fatal. Do not retry the removal. Check that the envelope file exists at the output path. If it does not, re-run the envelope build alone as its own Bash call. Then continue with the rest of the workflow.

After writing, output a single line:

```
docs created here: docs/tasks/<filename>
```

If a seed decision targets files that do not exist on the current branch (for example, files that live only on another stacked branch), flag it in the closing message. Because this skill uses a single branch, such a decision gets no build task here. After the `docs created here` line, print one line per such decision. Name the decision, the missing files, and the branch that owns them if you can find it. Do not drop the decision silently.

**Optional: PR size estimate.** Run this step only when the user asks for an estimate of the final PR size (lines of code and files changed). Find a merged PR in the same repo that made a similar change (an analog PR), for example with `gh pr list --state merged --search "<keywords>"`. Read its size with `gh pr view <number> --json additions,deletions,changedFiles`. Record the analog PR number, its lines added and deleted, and its changed-file count. Scale those numbers to the scope and task count of this breakdown. Print the estimate in the closing message after the `docs created here` line, and name the analog PR it is based on. Do not add the estimate to the task file unless the task schema has a field for it. If you find no good analog PR, say so and give a rough estimate from the task list, marked as not based on an analog.

Run `python3 ~/.dotfiles/claude-code-shared/scripts/shared/print-skill-next-steps.py to-tasks` and print the output as the closing suggestion. Output text like:

```
docs created here: docs/tasks/<filename>

Next steps:
<script output>
```

<!-- learning-capture:start -->
Read and execute `~/.dotfiles/claude-code-shared/resources/learning-capture.md`.
This skill's slug is `to-tasks`.
<!-- skill-done: to-tasks -->
  - `/dispatch-tasks` — tasks are ready to execute
<!-- learning-capture:end -->
