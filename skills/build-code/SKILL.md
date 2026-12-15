---
name: build-code
description: Execute tasks from a tasks JSON file sequentially, one build-runner spawn per task. Handles branching, status updates, blocker detection, leaf/blocker failure policy, and deferred HITL tasks without halting independent work. Use when user wants to run AI tasks from a docs/tasks/ file.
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

# Run Tasks

Execute tasks from a `docs/tasks/` JSON file sequentially. Each AFK task is executed in isolation by the `build-runner` agent — build-code itself never runs `/tdd` inline and never holds a task's full execution trace, only the compact receipt `build-runner` returns. Updates task status in the JSON as work progresses.

## Contract

**Format:** task file — see `contracts/task-contract.md` (schema_version: `"1"`)
**Role:** consumer

**Step-0 — validate input before processing:**
```bash
bash ~/.dotfiles/claude-code-shared/scripts/shared/validate-schema.sh \
  --instance ~/.dotfiles/claude-code-shared/contracts/task-schema.json \
  <input-path>
```
On non-zero exit: STOP. Report stderr to the user. Do not process the file.

## Process

### 1. Ask for task file and target

Always ask explicitly. Do not infer from context:

1. **Which task file?** List ALL `*.json` files in `docs/tasks/` (use `ls docs/tasks/*.json` or equivalent). Files may use either naming convention:
   - Legacy: `NNNN-slug.json` (e.g. `0002-invite-domain-check.json`)
   - Timestamped: `YYYYMMDD-HHMM-slug.json` (e.g. `20260512-1600-invite-domain-check-pr-fixes.json`)

   Show every file found regardless of prefix format. Present them as numbered options with the full filename.
2. **Which task ID?** Ask for a specific task ID (e.g. `T-0005`) or leave blank to run all `not_started` tasks in order.

Route the chosen path through resolve-ref.sh before reading (see `resources/resolve-ref-pattern.md`): Run `bash ~/.dotfiles/claude-code-shared/scripts/scaffolding/resolve-ref.sh $(basename <path>)`. On archive hit (output starts with `ARCHIVE:`), use the extracted content. On not-found (exit non-zero), surface the diagnostic and ask "Continue anyway?" — bypass rebuilds context from conversation.

Read the chosen JSON file.

**Pre-flight: fire context-loader in the background now.**
Check whether context sources exist:
```bash
[ -f CONTEXT.md ] || [ -n "$(find docs/adr -maxdepth 1 -type f -name '*.md' -print 2>/dev/null | head -n 1)" ]
```
This check works the same in bash and zsh. Do not test a bare glob such as `docs/adr/*.md`. zsh fails on a glob that matches nothing unless `null_glob` is set. Do not use a pipeline's exit code as the existence test either. `ls ... | head -1` exits 0 even when no file exists, because the pipeline returns `head`'s status. Test that the output is non-empty instead, as above.
If exit 0, spawn the `context-loader` agent immediately — do not wait for it yet. Continue to steps 2 and 3 while it runs. If exit non-zero, skip the spawn and use the inline fallback in step 3b.

### 2. Determine the run queue

If a specific task ID was given:
- Run that single task regardless of its current status.
- Still check its `blocked_by` dependencies (see step 4).

If no task ID was given, build the queue:
- Include all tasks with status `not_started`, `failed`, or `blocked`, in `id` order. Resumption is free: a `failed` task from a prior run is retried exactly like a fresh `not_started` task.
- A `blocked` task is a *parked* item, not a terminal one. Re-include it so its `blocked_by` is re-evaluated live at execution time (step 4a). If its blockers have since landed (`done`/`merged`), it runs; if not, step 4a re-parks it. This is what unsticks a task once its dependency completes, instead of excluding it by status forever. Mirrors the same rule in `dispatch-tasks` step 2.
- Skip tasks with status `in_progress`, `done`, `merged`, `needs_eyes`, or `deferred_hitl`.

### 3. Set up branching

Read `branching.strategy` from the JSON:

- **`"single"`** — check out or create `branching.branch` once before starting the queue. All tasks run on this branch.
- **`"per-task"`** — create each task's `branch` field value immediately before that task runs.

### 3b. Build the shared context brief and compute waves (once)

Before the loop starts, if the queue is non-empty:

**Collect context-loader result (pre-fired in step 1):**

If context-loader was spawned in step 1, collect its result now and capture the JSON payload as `context_brief`. If it is still running, wait for it here before proceeding.

If it was not spawned (no context sources found), set `context_brief` to the inline fallback:
```json
{"found":{"context_md":false,"adrs":false,"extra_sources":false},"vocabulary":[],"adrs":[],"sources":[],"missing":["CONTEXT.md","docs/adr/"]}
```

Reuse this same `context_brief` for every `build-runner` spawn in this run — never re-spawn `context-loader` per task.

**Detect tooling (once for the entire run):**
```bash
python3 ~/.dotfiles/claude-code-shared/scripts/build/detect-tooling.py <project_root>
```
Capture the JSON array as `tooling_manifest`. Reuse it for every `build-runner` spawn. Do not re-run detection per task.

Check that the manifest covers every language in the repo. The detector can miss a language, for example returning only JS tooling for a repo with a Python backend. If the repo has Python markers, such as `pyproject.toml`, `setup.py`, `setup.cfg`, `requirements*.txt`, `uv.lock`, `poetry.lock`, or `.python-version`, and the manifest has no Python entry, detect the Python tooling yourself. Find the package manager (for example uv, poetry, or pip), the test and lint commands, and the required Python version from `requires-python` or `.python-version`. Compare that version with the interpreter on `PATH` (`python3 --version`). Add the Python entries to `tooling_manifest`. If the available interpreter does not satisfy the required version, record the mismatch and the interpreter to use in `tooling_manifest`, so runners do not each discover it. Note the mismatch in the end-of-run summary. Run this interpreter check even when the manifest already lists Python, because the detector can name the tooling without checking the interpreter version. The detector can also report a language as `unknown` or return an entry with no test command. In that case, find the test command yourself. Check the project's CLAUDE.md, README, contributor docs, CI config, Makefile or task runner, and manifest scripts. Add the command you find to `tooling_manifest`, so runners do not each guess. If you cannot find a test command, ask the user for one before dispatching. If the user confirms the project has no tests, record that in `tooling_manifest`. Note any manually supplied test command in the end-of-run summary. Then preflight the test environment once, before any runner is dispatched. For each manifest entry with a test command, run a quick check that the command can start, for example a collect-only or dry-run mode, or one small test. Do not run a suite or command the project marks unsafe. If the preflight fails because of the environment, such as an interpreter that does not satisfy the required version or missing dependencies, show the error to the user before dispatching and ask how to proceed. Runners in that environment cannot run their tests, so their tasks would land unverified. Do not leave this for the end-of-run summary alone. A preflight that starts but reports existing test failures is not an environment problem. Note those failures and continue.

**Verify binary paths named by the seed or task file (once for the entire run):**
A seed or task description may name the path to a binary that tasks run, such as the `claude` launcher. That path can be wrong. Before any runner is dispatched, check that each named path exists and is executable, for example with `[ -x <path> ]`. To find the `claude` launcher, check `~/.local/bin/claude` first, then fall back to `command -v claude`. If the named path is missing but the binary resolves somewhere else, pass the resolved path in every build-runner prompt instead of the named one, and note the correction in the end-of-run summary. If the binary does not resolve at all, ask the user before dispatching the tasks that need it.

**Detect a linked-worktree project root (once for the entire run):**
```bash
[ "$(git -C <project_root> rev-parse --path-format=absolute --git-common-dir)" != "$(git -C <project_root> rev-parse --path-format=absolute --git-dir)" ]
```
Exit 0 means `project_root` is a linked worktree, not the main checkout. Set `linked_worktree = true`, otherwise `false`. Agent `isolation="worktree"` forks from the main checkout, not from the calling linked worktree, so `sync-worktree-base.sh` would refuse every runner (exit 3). When `linked_worktree` is true, skip `isolation="worktree"` and dispatch tasks serially in `project_root` instead of failing runners first. Note the fallback in the end-of-run summary.

**Detect tasks that target another repository (once for the entire run):**
A task can target a repository other than `project_root`, for example when its description or acceptance criteria name paths in a sibling repo. For each queued task, resolve the repository root of each path it names with `git -C <existing parent dir> rev-parse --show-toplevel`. Record the result as the task's `task_repo`. Harness `isolation="worktree"` forks only from `project_root`'s repository, so it cannot isolate a task whose `task_repo` is a different repo. Do not run such a task in `project_root`. Instead, create a worktree in the target repo yourself, for example `git -C <task_repo> worktree add <path> -b <branch> <base>`, where `<base>` is that repo's current `HEAD` after the step 4b.0 fetch. Spawn its runner without `isolation="worktree"`. Pass the new worktree path as its working directory, `task_repo` as its `project_root`, and `<base>` as its `wave_base`. Keep `trace_path` under the original `project_root`. Run the untracked-input check below, the step 4b.0 fetch, and the step 4d integration and post-merge tests against `task_repo`, not `project_root`. If `tooling_manifest` does not cover that repo, detect its tooling once and pass the repo's entries to its runners. If a task names paths in more than one repo, give each repo its own worktree, created the same way, and run the task serially. Pass the runner every worktree path together with its repo and that repo's `<base>`. Tell it to edit each repo's files only in that repo's worktree, never in the repo's main checkout. Tell it to commit separately in each repo, and ask it to list its commits per repo in the receipt. In step 4d, integrate each repo's commits into that repo's own branch. If a target repo cannot be found, ask the user before dispatching that task. Note each cross-repo task and its repo in the end-of-run summary. In step 7, offer push and PR separately for each repo that received commits.

**Commit untracked task inputs (once, before any runner spawns):**
Isolated worktrees contain only committed files. An untracked file that a task needs, such as a failing test written during debugging or a new fixture, is missing from every isolated runner's worktree. List the untracked files in `project_root` with `git ls-files --others --exclude-standard`. Compare them with the paths named in the queued tasks' descriptions and acceptance criteria. Commit each untracked file that a task names to the current branch in `project_root` before step 4 spawns any runner. Use a commit message that describes the content, not the task ID. Do not commit untracked files that no task names. Do not commit anything that looks like a secret or local config, such as `.env` files or credentials. Leave those in place and note them in the end-of-run summary. An isolated worktree cannot see an untracked file you leave uncommitted. So when a task names one of these files, do not run that task with `isolation="worktree"`. Run it serially in `project_root`, under the same rules given below for a task that names a modified tracked file. This check finds only untracked files. Also check tracked files with uncommitted changes. List them with `git diff --name-only HEAD`, which covers both staged and unstaged edits. Compare them with the paths named in the queued tasks' descriptions and acceptance criteria. An isolated worktree sees only the committed version of these files, so a runner there would work from stale content. Do not commit these edits yourself, because they may be the user's work in progress. When a task names a modified tracked file, do not run it with `isolation="worktree"`. Run it serially in `project_root`, the same way as the serial fallback in step 4a. If the task must edit that file, ask the user before you dispatch it. Staging the file would commit their uncommitted edits along with the task's change. Tell its runner not to stash, reset, or check out files, and to stage only the specific paths it changes, never `git add -A` or `git add .`. Also tell it to avoid forced recursive deletes, such as `rm -rf`, during cleanup. The session may run a hook that blocks destructive file-system commands, and a blocked call stops the cleanup partway. Delete specific files by path instead. Follow the same rule in your own cleanup commands. Note each such task and its modified paths in the end-of-run summary. When `linked_worktree` is true, runners work directly in `project_root` and can already see untracked files, so this commit is optional. List the committed paths in the end-of-run summary. The task file itself (the `docs/tasks/*.json` file this run reads) is also a task input. The check above does not cover it, because no task names it. So before each wave, including the first, confirm the task file is tracked with `git ls-files --error-unmatch <task-file-path>`. If git ignores it (check with `git check-ignore`), do not force-add it and do not hold the wave. Paste the task object into each runner prompt instead. Otherwise, if it is untracked, commit it to the current branch in `project_root` before that wave spawns any runner. Use a message that describes the content. Do not dispatch the wave until the check passes. You can skip this check when `linked_worktree` is true, because runners then read the file directly from `project_root`. Note any such commit in the end-of-run summary.

**Initialize breadcrumb:**
`breadcrumb = []` (compact receipts from tasks completed so far this run, across all waves).

**Handle HITL tasks upfront:**
Before computing waves, scan the queue for all tasks with `type == "HITL"`. For each:
- Set status to `deferred_hitl` in the JSON.
- Print the task's title, description, and acceptance criteria so the user knows a hands-on action is waiting.
- Add to the end-of-run report's `deferred_hitl` list.
- Remove from the AFK queue (HITL tasks are never waved).

If another queued task's `blocked_by` names a HITL task, that dependent task will correctly report `blocked` in wave blocker evaluation until a human completes the action; that is expected.

**Compute waves from the AFK queue:**

A wave is a maximal set of tasks that can run concurrently given the dependency graph. Compute iteratively:

```
done_ids = set of task IDs already in status "done", "merged", or "needs_eyes" in the JSON
wave_lists = []
remaining = AFK queue (non-HITL tasks)

while remaining is non-empty:
    wave = [t for t in remaining
            if all(b in done_ids for b in t.blocked_by)]
    if wave is empty:
        # Cycle or unresolvable dependency — mark all remaining tasks "blocked" and stop
        break
    wave_lists.append(wave)
    done_ids |= {t.id for t in wave}
    remaining = [t for t in remaining if t not in wave]
```

Tasks with `blocked_by = []` (or whose blockers are all already `done`/`merged`) enter **Wave 1**. Wave N+1 contains tasks whose blockers all appear in waves 1..N. Maximum 6 tasks execute concurrently within any wave.

**Same-file overlap check.** Dependency edges alone do not show when two tasks edit the same file. After computing `wave_lists`, check each wave for file overlap. For each task, collect the repository paths named in its description and acceptance criteria, including test files. Two tasks in the same wave overlap when their path sets share a file. Record each overlapping pair for that wave, with the shared paths. When tasks in a wave overlap, split them into separate sequential waves instead of running them in parallel. Keep the lowest task ID in the current wave. Move each task that overlaps a task kept in this wave into a new wave inserted directly after it. Repeat the check on the new wave until no wave holds an overlapping pair. Later waves stay after the inserted wave, so every task still runs after its blockers. The moved task then starts from the merged result, and its breadcrumb includes the earlier task's receipt. The generic breadcrumb does not say which earlier task shares files with the moved task. So when you spawn the moved task in step 4b.3, add an overlap note to its build-runner prompt. Name the earlier overlapping task's ID and title, list the shared paths, and point to that task's receipt in the breadcrumb. The runner can then build on the earlier changes to those files instead of redoing or undoing them. If the earlier task failed or was not integrated, its receipt is not in the breadcrumb. Say so in the note, so the runner does not expect those changes. Note each split and its shared paths in the end-of-run summary. Treat the check as best-effort. A task that names no paths cannot be checked, so note that the check could not cover it. Step 4a still checks for overlap at wave entry, as a fallback for overlaps this split missed.

### 3c. Browser verification run setup (only when any task has `browser_verify`)

Scan the AFK queue. If no task has a `browser_verify` field, skip this entire section and set `browser_run = null`.

If any task has `browser_verify`:

1. **Collect roles and repo:**
   - Gather all unique `role` values from `task.browser_verify.role` across tasks that have `browser_verify`.
   - Derive `repo` (Org/Repo string) from the git remote:
     ```bash
     git remote get-url origin | sed 's|.*github\.com[:/]\(.*\)\.git|\1|; s|.*github\.com[:/]||'
     ```
   - Derive `branch_slug` from the current branch:
     ```bash
     git rev-parse --abbrev-ref HEAD | tr '/' '-'
     ```

2. **Repo-policy preflight:** Before any auth call, check that `repo` is registered with a `browser_auth` profile in `~/.dotfiles/claude-code-shared/resources/repo-policy.json`:
   ```bash
   python3 -c 'import json,sys; e=json.load(open(sys.argv[1])).get(sys.argv[2]) or {}; sys.exit(0 if e.get("browser_auth") else 1)' ~/.dotfiles/claude-code-shared/resources/repo-policy.json <repo>
   ```
   On non-zero exit, browser-auth.py would return `SKIPPED` for every role. Skip the auth ensure calls below and treat every role as unavailable, so browser-checker skips the affected tasks. Do not edit repo-policy.json yourself. In the end-of-run summary, say that browser verification auth was skipped because the repo has no repo-policy.json entry with `browser_auth`, and tell the user to add one. Build-code continues with the rest of this section.

   **Auth ensure:** For each unique role, run:
   ```bash
   python3 ~/.dotfiles/claude-code-shared/scripts/build/browser-auth.py ensure --repo <repo> --role <role>
   ```
   - Exit 0: state is fresh. Continue.
   - Exit 1 (`SKIPPED: auth_expired` in output): log which role expired. Build-code continues — browser-checker will skip affected tasks and report `status: "skipped"`. Collect expired roles in `expired_roles` for the end-of-run summary.

3. **Base server boot:** Compute the merge-base SHA:
   ```bash
   base_sha=$(git merge-base HEAD origin/main)
   ```
   Look up the candidate server's primary port from `resources/app-launch-detection.md`. Use port `<primary_port + 1000>` as the base server's offset port.

   **Base-commit dev script preflight:** The base commit may not have the dev script that the candidate uses. For example, an older revision may use a different build setup with no such script. Before you start the base server, find the launch command for the candidate in `resources/app-launch-detection.md`. When that command runs a package script, check that the script exists in the manifest at `base_sha`. For a JS project, for example:
   ```bash
   git show "$base_sha:<manifest_path>" | python3 -c 'import json,sys; s=json.load(sys.stdin).get("scripts") or {}; sys.exit(0 if sys.argv[1] in s else 1)' <script_name>
   ```
   `<manifest_path>` is the manifest's path relative to the repo root, such as `package.json`. If the check exits non-zero, or the manifest does not exist at `base_sha`, skip `base-server.sh up`. Set `base_server_url = null`. In the end-of-run summary, say that the base commit has no `<script_name>` script, so baselines fall back to the pre-build snapshot path. When the launch command does not come from a package script, skip this check.

   Then start the base server:
   ```bash
   bash ~/.dotfiles/claude-code-shared/scripts/build/base-server.sh up --repo <project_root> --base-sha "$base_sha" --port <offset_port>
   ```
   The script takes named flags only and exits with "unknown argument" on positional arguments. `--repo` is the project root path, not the `Org/Repo` string from step 1.
   Capture the URL printed by the script as `base_server_url` (e.g., `http://localhost:4173`).
   - If `base-server.sh up` fails (non-zero exit): set `base_server_url = null`. Note in the end-of-run summary that baselines will fall back to pre-build snapshot path.

4. **Create run directory:**
   ```bash
   run_dir="<project_root>/docs/browser-checks/$(date +%Y%m%d-%H%M)-${branch_slug}"
   mkdir -p "$run_dir"
   ```
   Store the absolute path as `run_dir`.

5. **Verification Report artifact:** Using the Artifact tool (if available in this session), create a new artifact from `~/.dotfiles/claude-code-shared/resources/verification-report-template.html` with the `db` capability enabled. Store the returned artifact ID as `report_artifact_id` and the artifact URL as `report_artifact_url`.
   - If the Artifact tool is not available: set `report_artifact_id = null` and `report_artifact_url = null`.
   - Write the artifact URL to `docs/visual-changes/${branch_slug}/report-url.txt` (create parent directory if needed):
     ```bash
     mkdir -p docs/visual-changes/${branch_slug}
     echo "$report_artifact_url" > docs/visual-changes/${branch_slug}/report-url.txt
     ```
     If `report_artifact_url` is null, skip this write.

Store all gathered values as `browser_run = {base_server_url, repo, run_dir, base_sha, report_artifact_id, report_artifact_url, branch_slug, expired_roles}`.

### 4. Execute waves sequentially; tasks within each wave run in parallel

For each wave in `wave_lists`:

#### a. Blocker pre-check (wave entry)

Before launching any task in the wave, re-read the JSON to confirm each task's `blocked_by` IDs are all `done`, `merged`, or `needs_eyes`. If any blocker is not satisfied:
- Mark that task `blocked` in the JSON.
- If any other queued task in a later wave depends on this task, halt the entire run immediately. Report which task is blocked and why. Do not process further waves.
- Otherwise, park it (add to end-of-run summary) and exclude it from this wave's spawn set.

Also check external preconditions. `blocked_by` lists only task IDs from this file. It does not show whether work outside the file is in place. A task's description or acceptance criteria may depend on such work, for example a prerequisite PR, or a function or migration that must already be on the base branch. For each prerequisite like this, check that it has merged. For a PR, run `gh pr view <N> --json state,mergeCommit`. Then check that the change is in the branch, for example with `git merge-base --is-ancestor <merge_commit> HEAD` or by searching for the named symbol. If the prerequisite has merged but is missing from `HEAD`, the branch is behind its base. Step 4b.0 refreshes the branch, so check again after that refresh and before you spawn the task. If the prerequisite has not merged, or is still missing after the refresh, handle the task the same way as an unsatisfied `blocked_by`. Mark it `blocked`, and in the end-of-run summary, name the missing prerequisite. If a task names no external prerequisite, skip this check.

Then check that isolation is safe for this wave before fanning out isolated build-runners. Isolation is unsafe when `linked_worktree` is true (step 3b), since isolated worktrees fork from the main checkout and not the current branch. It is also unsafe when two or more tasks in the wave are likely to edit the same file, for example when their descriptions or acceptance criteria name the same path. Parallel worktrees would then fail the base sync or conflict at merge. At this point, same-file tasks stay in this wave and run one after another through the serial fallback below. They are not merged into one task, and they are not moved to a new wave here. Tasks created from review findings get the same handling as any other task. Isolation is also unsafe when an earlier wave was integrated by cherry-pick (step 4d). In that case the wave base carries commits that are not on `main`. Harness `isolation="worktree"` bases each worktree on the remote default branch, not on `project_root`'s branch, so build-runner's base sync is likely to refuse. Isolation is also unsafe when a task's deliverables will not be committed. Check this before dispatch. For each path that the task's description or acceptance criteria say to create or change, run `git check-ignore <path>`. This works even when the path does not exist yet. Also read the task for instructions not to commit its outputs. Step 4d integrates only commits. So a gitignored or uncommitted file written in an isolated worktree is lost when the worktree is removed. Run such a task in `project_root`. In step 4d, treat its empty branch as no-commit-expected, not as a failure. Note each such task and its uncommitted paths in the end-of-run summary. When isolation is unsafe, omit `isolation="worktree"` for this wave. Run its tasks serially in `project_root`, one Agent call per task, the same way as the linked-worktree exception in step 4b.3. Pass the current `git rev-parse HEAD` as `wave_base`. Note the serial fallback and its reason in the end-of-run summary.

Before dispatch, check destructive acceptance criteria. For each task in the wave, find every directory that its description or acceptance criteria say to delete. List each directory's current contents in `project_root`, for example with `find <dir> -type f`. Run this at wave entry, so earlier waves' merged changes are included. Compare the listing with the files the task accounts for. If the directory holds files the task does not mention, deleting the whole directory may remove live code. Add the listing to that task's build-runner prompt. Tell the runner to delete only the files the task covers and to report any files it kept. Note the mismatch in the end-of-run summary. If a targeted directory does not exist, note that in the prompt as well. Skip this check for tasks that delete no directory.

Before dispatch, also scan each task's acceptance criteria for items that need a push, a PR, or a remote CI result. Examples include "push the branch", "open a PR", or "confirm the PR's CI run is green". A runner cannot meet these from its isolated worktree, and this skill pushes only in step 7. Reserve each such item for yourself. In that task's build-runner prompt, list the reserved items and tell the runner that the orchestrator owns them and will check them after integration. Tell the runner not to push, open a PR, or wait on CI for them. The runner still meets every other criterion. After the push in step 7, check each reserved item, for example with `gh pr checks <pr>`. Report the result in the end-of-run summary. If step 7 is skipped, for example with `local_only: true` or when the user declines the push, list the reserved items as unmet in the end-of-run summary. Skip this scan for tasks whose criteria name no push, PR, or CI item.

#### b. Launch the wave concurrently (cap: 6)

For each task in the wave (up to 6 at a time — if the wave has more than 6 tasks, process in batches of 6):

Take the spawn set for this wave directly from its entry in the computed `wave_lists` (step 3b, including any overlap splits). Remove only the tasks that step 4a parked. Do not rebuild the set from memory, from the task file's order, or from a summary of the wave plan. When the plan was computed by a script, read the wave's task IDs from that script's output. Each batch of 6 is a slice of this same list. Right before each spawn, check that the task ID is in this wave's computed list. Step 4a's blocker re-check does not catch a task from a later wave whose blockers happen to look satisfied. If an ID is not in the list, do not spawn it. Rebuild the spawn set from the wave list, then launch. Apply the same check to serial-fallback runs and to re-dispatches.

0. Before spawning any worktree in the wave, run `git fetch origin` so local refs match the remote that agent worktrees fork from. After the fetch, count how many commits the current branch is behind the base with `git rev-list --count HEAD..origin/main`. Log the count. A non-zero count means the branch may lack prerequisite work that has already merged to the base, so note the count in the end-of-run summary. Then fast-forward local `main` to `origin/main`. When `main` is checked out, run `git merge --ff-only origin/main`. On any other branch, run `git fetch origin main:main` instead, because merging `origin/main` there would pull main into the working branch. If there is no `origin` remote, or the fetch or fast-forward fails (e.g. offline, or local `main` has diverged), log it and continue. The `main:main` fetch updates only local `main`. It does not refresh the working branch. So when the current branch is not `main` and the behind count is non-zero, update the working branch too, before you record `wave_base`. If the branch has no commits of its own (`git rev-list --count origin/main..HEAD` is 0), run `git merge --ff-only origin/main`. If it has its own commits, merging or rebasing changes the branch's history, so ask the user before you merge `origin/main` into it. Do this especially when a queued task depends on work that has already merged to the base. If the user declines, continue on the current branch and note in the end-of-run summary that the branch stayed behind. Then record the shared branch tip once per wave: `wave_base=$(git rev-parse HEAD)`. Step 4d uses it to detect diverged worktrees. When a wave runs in batches, check the base again before dispatching each batch. Run `git rev-parse HEAD` and compare it with `wave_base`. If HEAD has moved, for example because an earlier batch was integrated or the fast-forward changed the branch, set `wave_base` to the current HEAD and pass that value to this batch's runners. Do not dispatch a batch with a stale `wave_base`. The merge-time ancestry check in step 4d catches a wrong base only after the work is done.
   **Exit-3 recovery:** if a build-runner reports that `sync-worktree-base.sh` exited 3, the worktree forked from a remote `main` that is ahead of local `main`. Re-run this step's fetch and fast-forward, record a fresh `wave_base`, and re-spawn that task once with `isolation="worktree"`. If it exits 3 again, or the sync script refuses with any other error, mark the task `failed`. Stop before starting the next wave, show the user the script's error, and ask how to proceed. Do not edit the shared sync script or repair worktrees on your own. The refusal may be correct, and the user decides the fix. Do not repair a sync refusal with destructive git commands, such as `git reset --hard`, `git checkout --force`, `git clean -fd`, or force-deleting branches or worktrees, unless the user explicitly asks for that command. This ban on `git reset --hard` covers only repairing a sync refusal. It is not the rule for build-runner runs in the main tree. The ban on force-deleting also covers only branches and worktrees when repairing a sync refusal. It does not cover forced file deletes during cleanup. Those follow the cleanup rule in step 3b, because the session may run a hook that blocks destructive file-system commands. Do not silently fall back to running the task in place on the shared branch.
1. Update task status to `in_progress` in the JSON.
2. If `branching.strategy` is `"per-task"`, derive the task's branch name now (do NOT check it out yet — the worktree handles isolation):
   - Read `export_url` from the task object (may be `null` or absent).
   - If `export_url` is a GitHub issue URL (matches `https://github.com/<org>/<repo>/issues/<N>`), extract `<N>` (the last path segment as an integer). Insert a `gh-<N>` segment immediately after the task-ID segment in the branch name. For example: `feat/t-0023-gh-42-bootstrap-auth-schema`. Also set `GITHUB_CLOSES=<N>` in the environment so `gxpush` appends `Closes #<N>` to the PR body automatically.
   - If `export_url` is `null`, absent, or does not match a GitHub issue URL, skip both steps silently.
3. Spawn one `build-runner` agent per task, all in a **single Agent tool call** (so they run concurrently). Exception: when `linked_worktree` is true (step 3b), omit `isolation="worktree"` and spawn the wave's runners serially, one Agent call per task, waiting for each receipt before starting the next. Each runner works directly in `project_root`, so concurrent runners would collide on the same checkout. The exit-3 recovery in step 0 does not apply:

```
Agent(subagent_type="build-runner", isolation="worktree",
      prompt="<task object JSON, context_brief, tooling_manifest, breadcrumb, taskfile_basename, project_root, wave_base>")
```

**build-runner cannot use MCP tools.** Its toolset does not include MCP servers, such as connectors to external document, ticket, or workspace services. A task whose work can only be done through an MCP tool cannot finish inside build-runner. Before dispatch, check each task's description and acceptance criteria for work that needs an MCP tool. Route such a task to a general-purpose agent that has the needed tools, and pass it the same prompt fields listed below. Note each rerouted task in the end-of-run summary.

Pass per task:
- `wave_base` — the SHA recorded in step 0. build-runner syncs its worktree onto it before any work, so it never has to pull feature commits in itself.
- `task` — this task's full object (`id`, `title`, `type`, `description`, `acceptance_criteria`, `browser_verify` if present).
- `context_brief` — the brief built once in step 3b.
- `tooling_manifest` — the manifest built once in step 3b.
- `breadcrumb` — the `breadcrumb` list from **prior waves only** (receipts from tasks that completed in earlier waves). Do NOT include same-wave receipts — concurrent tasks must not depend on each other's output.
- `taskfile_basename` — basename of the task file.
- `project_root` — absolute project root path.

When `browser_run` is non-null (set in step 3c), also pass:
- `base_server_url` — `browser_run.base_server_url` (may be null if base server failed to start; build-runner will fall back gracefully).
- `repo` — `browser_run.repo`.
- `run_dir` — `browser_run.run_dir`.
- `base_sha` — `browser_run.base_sha`.
- `report_artifact_id` — `browser_run.report_artifact_id` (may be null if no Verification Report was created).

**When `local_only: true` is set at the task file root**, include this explicit instruction in every build-runner prompt:

> "Do NOT push or create a PR. The task file has `local_only: true` — all changes must remain as local commits only."

**Pass repo-specific safety rules to every runner.** Before the first spawn, collect the project's safety constraints as `safety_rules`. This is a short list of plain instructions. Look in the project's CLAUDE.md or agent instructions, its contributor docs, and anything the user said this session. Look for commands or test suites that are unsafe to run. One example is a suite or script that runs destructive git or cleanup commands against the real repository instead of a sandbox. Write each rule as a direct instruction, for example "Do not run <script>. It deletes branches in the real repository. Run the targeted tests instead." Include `safety_rules` in every build-runner prompt. This covers re-dispatches and serial-fallback runs too. If you learn a new constraint mid-run, add it to `safety_rules` and pass it to every later spawn. Runners do not inherit the instructions you received, so rules that are not in the prompt do not reach them. If you find no constraints, omit the field. List the rules you passed in the end-of-run summary.

**Tell every runner to run each touched package's full test directory.** In every build-runner prompt, including re-dispatches and serial-fallback runs, tell the runner to run the whole test directory of each package or module it changes, not only the test files next to its edits. A package's test directory often holds invariant or architecture tests, such as rules about which dependencies or constants a module may contain. A change can pass its nearby tests and still break one of these. Use the test command from `tooling_manifest`, scoped to that directory. State in the prompt that the required run includes the package's invariant or architecture tests. If those tests live outside the package's test directory, for example in a repo-level architecture suite, tell the runner to run them too. If a package has no test directory of its own, tell the runner to run the tests that cover it instead. Tell the runner to list the test directories it ran in its receipt's `tests` field.

**Tell every runner to commit before it reports done.** Include this sentence in every build-runner prompt, including re-dispatches and serial-fallback runs: "You MUST git commit your changes before you report `done` or `needs_eyes`." Staged or uncommitted edits never reach the shared branch. Step 4d finds no commits on the branch and marks the task `failed`. Tell the runner to run `git status --porcelain` before it reports, so no task changes are left uncommitted. If it cannot commit, it should report `failed` and give the reason. Leave this instruction out for no-commit-expected tasks (step 4d), which change only state outside the repository.

build-runner runs the full `/tdd` cycle, the runner-based validation gate, and browser verification (if applicable) internally within its isolated worktree, and writes the full trace to `docs/tasks/.logs/<taskfile-basename>/<task.id>.md`. build-code never sees that trace — only the receipt.

Also pass `trace_path` to every runner. Set it to the absolute path `<project_root>/docs/tasks/.logs/<taskfile_basename>/<task.id>.md`. In the prompt, tell the runner to write its trace to that exact path in `project_root`, not to a path relative to its working directory. An isolated runner's working directory is its worktree, so a relative path puts the trace inside the worktree, where build-code cannot find it. A trace written inside the worktree can also get committed and then merged in step 4d. If the runner still cannot write outside its worktree, tell it to write the trace to a gitignored path in the worktree and never stage or commit it. Before you give that instruction, confirm the path is ignored with `git check-ignore <path>`. The copy-back in step 4c remains the fallback. Never keep new trace logs out of history by untracking a whole directory, such as `git rm --cached -r`. That also untracks every log committed earlier.

#### c. Collect all receipts for the wave

Wait for all concurrent build-runner agents to complete. While you wait, watch each runner for stalls. A runner can sit for hours waiting on its own background command, with its changes still uncommitted. Pick a stall limit for the run, for example 30 minutes, and note it in the end-of-run summary. Check each running runner's working directory periodically for new writes. For an isolated runner, that is its worktree. For a serial-fallback runner, it is `project_root`. New writes include changed files (`git status --porcelain`), new commits (`git log -1 --format=%ct`), and file modification times. If a runner has made no writes for longer than the stall limit, send it a status message. Ask what it is waiting on. Tell it to commit work that already passed its validation gate, instead of waiting on optional checks, and to put a time limit on any background command. A long test run can be a legitimate reason for no writes, so do not stop or fail a runner on the stall check alone. If it does not respond or make progress after the message, note the stall in that task's `summary` and in the end-of-run summary. For each receipt, parse: `status`, `summary`, `files_touched`, `tests`, `pr`, `log_path`, `follow_ups`. Valid status values are `"done"`, `"failed"`, and `"needs_eyes"`. A `"needs_eyes"` receipt is non-blocking — treat it as successful for wave progression and merging.

After each runner finishes, confirm the trace file at `log_path` exists. Check `project_root` and, for an isolated runner, its worktree. Do not take a receipt's `log_path` on trust. Also compare it with the expected path, `docs/tasks/.logs/<taskfile_basename>/<task.id>.md`. Build it from the exact `taskfile_basename` value passed to the runner. If the two differ, for example when the directory name drops or adds the file extension, move the trace to the expected path and set `log_path` to that path. Note the mismatch in the task's `summary`. An isolated runner often writes its trace inside its own worktree, so the file is missing from `project_root`. When the file exists only in the worktree, copy it to the same relative path under `project_root` (`mkdir -p` the parent first) before the worktree is merged or removed. Then `log_path` resolves from the project root. Skip the copy for runners that worked directly in `project_root`. After the wave's merges in step 4d finish, commit the checked trace files to the current branch in `project_root`. Put them in one commit for the wave, separate from the task commits. Stage only the trace files, and write a message that describes the content, not a task ID. Commit only from `project_root`, never from inside a runner's worktree. If the trace path is gitignored (check with `git check-ignore`), do not force-add it. Leave it uncommitted and note that in the end-of-run summary. If `log_path` is empty or no file exists there, you may re-prompt the runner once to write its trace, if it can still be reached, and then check again. If the file is still missing, add "Trace log missing at <log_path>." to the task's `summary` and remove the `log_path` field. The task schema allows only a string there, so never write null. Step 4e writes this checked `log_path`, not the receipt's original value, so the task file never points at a trace that does not exist. Show `missing` in that row's `Log` column in the end-of-run summary. A missing log alone does not change the receipt's status. Flag the task instead. List its ID under a "Missing trace logs" heading in the end-of-run summary, so the user knows the trace cannot be inspected. Without the trace, the lint and test check below has only the receipt's `tests` field as evidence. If that field shows no lint or test run, re-dispatch the task as that check describes.

Also confirm the runner ran its required lint and test steps before you accept a `done` or `needs_eyes` receipt. Look for evidence in the receipt's `tests` field and in the trace at `log_path`, such as the lint and test runner invocations and their results. Skip this check when nothing required those steps, for example a no-commit-expected task (step 4d) or a `tooling_manifest` with no lint or test command. If there is no evidence the lint and test runners ran, re-dispatch the task once and tell the runner to run them. If the second receipt still shows no evidence, mark the task `failed`. Override `receipt.status = "failed"` and add "Required lint/test runners were not invoked." to its `summary`. Do not accept the result on the receipt's word alone. Evidence that the runners ran is not enough. Also check that they passed. If the receipt's `tests` field or the trace shows failing tests or lint errors, do not merge the task, even when the receipt says `done` or `needs_eyes`. Mark it `failed` before step 4d. Override `receipt.status = "failed"` and add "Receipt reported failing tests." to its `summary`. The exception is a failure that also occurs at `wave_base`. That failure existed before the task, so it does not block the task. Note it in the end-of-run summary instead.

#### d. Merge worktree branches sequentially

After all tasks in the wave complete (regardless of individual pass/fail), merge each task's worktree branch into the shared branch **one at a time** in task-ID order:

**No-commit-expected tasks.** Some tasks change only state outside the repository, such as editing a PR title or body, posting a comment, or updating a ticket. They finish with no commits by design. Treat a task as no-commit-expected when its `task_type` is set and is not `code`, or when its description and acceptance criteria name no repository file to change, only an external action (for example a `gh pr edit` call). Its worktree branch has nothing to merge.

Run this merge loop as a bash script, not as an inline shell loop typed into the session. Write it to a temporary file and run it with `bash`. Hold the task branches, SHAs and commit ranges in bash arrays, for example `branches=(...)` and `picks=($(git rev-list ...))`. Expand them quoted, as in `"${branches[@]}"`. Never iterate over a space-separated string variable. zsh does not word-split unquoted parameters, so a loop like that runs once over the whole list.

**Skip-worktree check.** Before the wave's first merge or cherry-pick, list the files marked skip-worktree in `project_root`: `git ls-files -v | grep '^S'`. A file with this flag can hold private local edits that `git status` does not show. Git refuses a merge or cherry-pick that would update such a file. If the list is empty, continue. Otherwise, compare the flagged paths with the files each task branch changes, for example `git diff --name-only "$wave_base" <task-worktree-branch>`. When a flagged file is in that set, handle it on purpose before integrating that task. Do not silently clear the flag or discard its local edits. Note the flagged paths in the end-of-run summary.

For each task in the wave (in order):
- If `receipt.status == "failed"`: skip the merge for this task. Its worktree branch is abandoned.
- If `receipt.status == "done"` or `receipt.status == "needs_eyes"`: first check the worktree forked from this wave's base. Ancestry alone is not enough. A worktree forked from a newer `main` can still contain `wave_base` and pass the ancestry check. So also confirm that every commit after `wave_base` belongs to the task:
  ```bash
  git merge-base --is-ancestor "$wave_base" <task-worktree-branch>
  total=$(git rev-list --count "$wave_base"..<task-worktree-branch>)
  upstream=main; git rev-parse --verify -q origin/main >/dev/null && upstream=origin/main
  own=$(git rev-list --count <task-worktree-branch> ^"$wave_base" ^"$upstream")
  git diff --stat "$wave_base" <task-worktree-branch>
  ```
  Compare the files in the `diff --stat` output with the task's expected files. Expected files are the receipt's `files_touched` plus any paths named in the task's description or acceptance criteria. A few extra files the task plausibly explains, such as tests or lockfiles, are fine. If the diff touches files the task cannot explain, treat the worktree as diverged, the same as a failed ancestry or count check.
  If the ancestry check exits non-zero, `total` differs from `own`, or the diff shows unexplained files, the worktree branched from somewhere else (e.g. an advanced `main`) and carries commits that are not the task's. Expect this, not as a rare case. Harness `isolation="worktree"` bases each worktree on the remote default branch (usually `origin/main`), not on `project_root`'s current branch. So do not assume build-runner's step-0 sync onto `wave_base` will succeed. It can refuse, or the worktree can carry unrelated `main` commits. Do NOT merge, since `--no-ff` would pull in unrelated history. Cherry-pick only the task's own commits instead:
  `git cherry-pick $(git rev-list --reverse <task-worktree-branch> ^"$wave_base" ^HEAD ^"$upstream")`.
  Compute the range against `wave_base`, not local `main`. Local `main` can be stale, so `^main` may let unrelated upstream commits through. `upstream` is `origin/main` (fetched in step 4b.0), or local `main` when there is no `origin/main`. `^"$upstream"` also drops upstream commits when the worktree forked from a remote `main` that does not contain `wave_base`. Set `upstream` again in any new shell or merge script, using the line in the check block above. Use this same range for every cherry-pick in this step, including the default cherry-pick below.
  On cherry-pick conflict, run `git cherry-pick --abort` and treat it like a merge conflict (below).
  After a clean cherry-pick that touched any `package.json`, run `python3 ~/.dotfiles/claude-code-shared/scripts/build/check-json-dupe-keys.py <each touched package.json>`. On non-zero exit, fix the duplicate keys and amend before the next task.
  Confirm the worktree branch has its own commits. This empty-branch check is mandatory for every `done` or `needs_eyes` task, whether or not the checks above pass. Run it before step 4e records the task, and never record a task `done` without it. On the diverged path, run it before the cherry-pick above, against the task's own range: `git rev-list <task-worktree-branch> ^"$wave_base" ^HEAD ^"$upstream"`. Treat an empty result there the same as an empty output below. When both checks pass, run:
  ```bash
  git log --oneline HEAD..<task-worktree-branch>
  ```
  If the output is empty and the task is no-commit-expected (defined above), the empty branch is the expected result. Do not mark it failed. Skip the merge, keep the receipt's status, leave `commit` null, and continue to the next task. If a no-commit-expected task did produce commits, merge them normally.
  Otherwise, an empty output means the fix was left staged or uncommitted in the worktree. Do NOT merge. Mark this task `failed`, override `receipt.status = "failed"`, and add to `summary`: "Worktree branch has no commits. Changes were not committed." Continue to the next task. Otherwise, integrate by cherry-picking the task's own commits by default, even when both checks pass: `git cherry-pick $(git rev-list --reverse <task-worktree-branch> ^"$wave_base" ^HEAD ^"$upstream")`. This keeps unrelated history out of the shared branch if the checks above miss a diverged base. Run the same `package.json` duplicate-key check after the pick. Fall back to `git merge --no-ff <task-worktree-branch>` only when the task's commits cannot be replayed linearly, for example when the branch itself contains merge commits. Commit and merge messages describe the change only. Never include the task ID (`T-xxxx`) or the worktree branch name. Amend a picked commit message that does.
  - On success: the cherry-pick or merge is committed to the shared branch. Record `task_commit=$(git rev-parse HEAD)` for this task right away. Step 4e writes it to the task's `commit` field.
  - On conflict (`git cherry-pick` or `git merge` exits non-zero): first check whether every conflict is additive. Parallel tasks often append to the same shared file, so expect this. A conflict is additive when, in every conflicted hunk, both sides only add new lines, such as new list entries, test cases, or registrations, and neither side changes or deletes an existing line. Resolve an additive conflict by keeping both sides' additions, earlier task ID first, and removing the conflict markers. Then run the tests that cover the conflicted files before you continue. If they pass, `git add` the files, continue the cherry-pick or merge, and add "Additive merge conflict resolved in <files>." to the task's `summary`. This also applies to a conflict in the diverged-worktree cherry-pick above, so check for an additive conflict before aborting there. The conflict is semantic if any hunk changes or deletes existing lines, if keeping both sides would duplicate a key or definition, or if the tests fail. Do not resolve a semantic conflict by hand. Run `git cherry-pick --abort` or `git merge --abort` to match. Mark this task `failed` in the JSON. Override `receipt.status = "failed"`. Add a note in the task's `summary`: "Merge conflict during wave integration." Continue to the next task — do not halt.

**Post-merge test run in the main checkout.** Do not wait for the whole wave to test merged work. After each task's cherry-pick or merge succeeds, and before you integrate the next task, run the tests that cover that task's `files_touched` in `project_root`. Include existing tests that exercise those files, not only the task's new tests. Do the dependency check below before the wave's first integration. If a test fails at this point, the task you just integrated caused it, so you do not need to bisect. Fix it before the next integration. If you cannot fix it, undo that task's integration with `git revert --no-edit` on its commits, mark the task `failed`, and add "Broke existing tests when merged." to its `summary`. The per-wave run below still applies, because it catches failures that come from combining tasks. After the wave's merges finish, and if at least one task was integrated, run the tests that cover the integrated tasks' `files_touched` in `project_root`. Use the commands from `tooling_manifest`. A worktree pass does not prove a main-checkout pass. Worktrees lack git-ignored directories, such as generated, synced, or installed files, so tests can behave differently in the main checkout. Skip this run when `tooling_manifest` has no test command. Note the skip in the end-of-run summary. Before running, confirm the checkout has its dependencies installed, for example `node_modules` for a JS project or the virtualenv for a Python project. A linked worktree or fresh checkout often has none. If they are missing, install them first with the package manager from `tooling_manifest`, or run the tests in a checkout that already has them. Treat a failure caused only by missing dependencies as an environment problem, not a task failure. Install the dependencies and re-run before marking any task `failed`. If a test fails here that passed in the runner's worktree, find the integrated task whose files the failing test covers. Fix the failure before the next wave starts, or mark that task `failed`. Override `receipt.status = "failed"` and add "Failed post-merge test run in main checkout." to its `summary`. Do not report a task as `done` on its worktree test result alone. After the targeted tests pass, run the project's full test suite once in `project_root`. Use the full-suite command from `tooling_manifest` or the project's documented run-all script. `safety_rules` apply to you here too. Never run a suite or script they mark unsafe. Note the skip in the end-of-run summary. Per-task runners run only their own tests, so a merged change can break tests that no task touched. If a test fails in the full suite, check whether it also fails at `wave_base`. A failure that also occurs there existed before this wave, so note it in the end-of-run summary instead of failing a task. A failure that does not occur at `wave_base` is new. Find the integrated task whose changes cause it, then fix it or mark that task `failed` in the same way as above. If the project has no full-suite command, skip this run and note that in the end-of-run summary. If the suite is too slow to run after every wave, run it once after the final wave instead, and note that in the end-of-run summary too.

#### e. Write receipts back into the task JSON

For each task in the wave (after its merge attempt):

1. **Write the receipt:**
   - Set `summary`, `files_touched`, `tests`, `log_path` directly from the receipt.
   - If the merge in step 4d succeeded, set `commit` to that task's `task_commit`. This SHA is the task's own fix, so a `reply` task can point a reviewer at exactly the change for its comment.
   - If `receipt.status == "done"`: set task `status` to `done` and `pr` to a suggested `gh pr create` command the user can run (do not run it).
   - If `receipt.status == "needs_eyes"`: set task `status` to `needs_eyes`. Set `pr` to the same suggested command. A `needs_eyes` task is considered successful — it produced code changes, but one or more visual captures need async reviewer attention in the Verification Report.
   - If `receipt.status == "failed"`: set task `status` to `failed`.
   - Write the updated JSON immediately.

2. **Merge follow-ups.** For each item in `receipt.follow_ups`:
   - Deduplicate against existing `follow_ups` in the JSON (skip if a similar title already exists).
   - Assign `"id"` by counting existing `follow_ups` and using the next sequential `FU-XXX` (zero-padded to 3 digits).
   - Append with `"source": "discovered"` and `"trigger_task"` set to this task's ID.
   - Each entry must match the task schema's follow-up shape. It needs exactly the fields `id`, `title`, `steps`, `trigger_task`, and `source`. `steps` is a non-empty array of strings, one specific action per item. Put the instructions in `steps`. Do not use a `description` field, because the schema forbids extra fields and the file will fail validation. If a receipt's follow-up uses a different field name, such as `description`, map its text into `steps` before writing.
   - Write the updated JSON immediately.

3. **Thread the breadcrumb forward.** On success (`receipt.status == "done"` or `"needs_eyes"`), append a compact entry — `{id, title, summary, files_touched}` — to `breadcrumb`. This breadcrumb is available to all tasks in **subsequent waves** but not to same-wave siblings.

#### f. Apply the AFK obstacle policy for failed tasks

After processing all receipts in the wave:

Tasks with `status == "needs_eyes"` are never failures — skip them in this step entirely.

For each task whose final `status == "failed"`:
- Determine if any task in a later wave depends on this one (a **blocker** task) or not (a **leaf** task).
- **Leaf task failure:** add to the end-of-run report's `failed` list (with `log_path`). Do not halt — continue to the next wave.
- **Blocker task failure:** halt the entire run immediately. Do not process further waves. Frame this as a **scoping signal, not a retry target**: something about this task's acceptance criteria, description, or dependency graph doesn't match reality (an unstated dependency, wrong assumption, or oversized slice), and the recommended next step is to re-grill or re-seed this part of the plan, not to blindly re-run build-code hoping for a different result. Include `log_path` so the user can inspect the full trace before deciding how to re-scope.

#### g. Advance to the next wave

The next wave begins on the merged state left by the current wave. Only tasks whose blockers all ended in `done` or `needs_eyes` status advance to the next wave (the wave algorithm already computed this, but re-confirm at step 4a).

### 4b. Debug cleanup (only when `producer: "debug"`)

Read the root `producer` field of the tasks file. If it is `"debug"` and all fix tasks reached `done`, run the debug end-of-run cleanup automatically — this is AFK work, not a follow-up:

- Execute the "Debug cleanup and post-mortem" runbook from `~/.dotfiles/claude-code-shared/resources/hitl-steps-runbooks.md` (this is debug Phase 5): capture a pre-cleanup test baseline, remove all `[DEBUG-...]` instrumentation, delete throwaway harness files and stale `docs/browser-checks/` run dirs, re-run the suite and confirm no new failures, and state the winning hypothesis in the PR description.
- If cleanup introduces new test failures, treat it as a regression and fix before proceeding.

If `producer` is anything other than `"debug"`, skip this step.

### 4c. Browser verification run teardown (only when `browser_run` is non-null)

If `browser_run` is null, skip this section.

#### a. Shut down the base server

```bash
bash ~/.dotfiles/claude-code-shared/scripts/build/base-server.sh down --repo <project_root> --base-sha "$base_sha" --port <offset_port>
```

Pass the same `--repo`, `--base-sha` and `--port` values that `base-server.sh up` used in step 3c. The script takes named flags only and requires `--repo` and `--base-sha` for `down` too. Skip this call if `base-server.sh up` was skipped or failed (`base_server_url` is null). This is a best-effort call — log any errors but do not halt the run.

#### b. Export Publication

Scan `browser_run.run_dir` for browser-check-result-v2 JSON files (written by build-runner into subdirectories of `run_dir`). Build a flat list of all captures across all result files.

For each capture, apply the export filter:
- **Skip** captures where: `verdict == "expected"` AND the task's `browser_verify.expected_visual_change == "none"`.
- **Include** all other captures (verdict `needs_eyes`, `unexpected`, `regression`, or `expected` with a non-none `expected_visual_change`).

For each included capture, numbered starting at `01`:
```bash
mkdir -p docs/visual-changes/${browser_run.branch_slug}
cp <capture.baseline_png> docs/visual-changes/${browser_run.branch_slug}/<N>-<spec>-<viewport>-before.png
cp <capture.candidate_png> docs/visual-changes/${browser_run.branch_slug}/<N>-<spec>-<viewport>-after.png
```
Where `<N>` is zero-padded to two digits, `<spec>` is the check spec name (slugified), and `<viewport>` is the viewport name (e.g., `desktop`, `mobile`).

Write `docs/visual-changes/${browser_run.branch_slug}/pr-snippet.md`:

```markdown
## Visual changes

| # | Spec | Viewport | Verdict | Before | After |
|---|------|----------|---------|--------|-------|
| 01 | login-flow | desktop | needs_eyes | ![before](01-login-flow-desktop-before.png) | ![after](01-login-flow-desktop-after.png) |
...

> <N_expected> expected, <N_needs_eyes> needs_eyes
```

Count `N_expected` and `N_needs_eyes` across **all** captures in the run (not just exported ones) for the summary line. If no captures qualify for export, still write `pr-snippet.md` with the summary line and an empty table body.

#### c. Ensure report-url.txt is written

If `browser_run.report_artifact_url` is non-null and `docs/visual-changes/${browser_run.branch_slug}/report-url.txt` does not yet exist:
```bash
mkdir -p docs/visual-changes/${browser_run.branch_slug}
echo "$report_artifact_url" > docs/visual-changes/${browser_run.branch_slug}/report-url.txt
```

### 5. End-of-run summary

Print a consolidated status table in the conversation. Every row that reached `done`, `needs_eyes`, `failed`, `deferred_hitl`, or `blocked` gets a `Log` column pointing at its trace (blank for tasks that never reached build-runner, e.g. `blocked` from a dependency check):

```
Run complete — docs/tasks/20260512-1423-user-auth-flow.json

 ID      Title                        Result           Log
 ──────  ───────────────────────────  ──────────────  ─────────────────────────────────
 T-0023  Bootstrap auth schema        done             docs/tasks/.logs/.../T-0023.md
 T-0024  Login endpoint               needs_eyes       docs/tasks/.logs/.../T-0024.md
 T-0025  Design review (HITL)         deferred_hitl    —
 T-0026  Token refresh flow           failed           docs/tasks/.logs/.../T-0026.md
 T-0027  Logout endpoint              blocked          —

Deferred HITL tasks requiring human action:
  T-0025 — Design review: confirm token storage approach

Failed / blocked tasks:
  T-0026 — Token refresh flow: leaf failure, skipped. Inspect docs/tasks/.logs/.../T-0026.md.
  T-0027 — Logout endpoint: blocked by T-0026.

If a blocker task failed (halted the run): frame it as a scoping signal, not a retry target.
Re-grill or re-seed the affected slice before re-running — see docs/tasks/.logs/.../<task>.md for the full trace.

needs_eyes tasks (visual captures awaiting review):
  T-0024 — Login endpoint: 1 needs_eyes capture. Review: docs/visual-changes/feat-login/report-url.txt

Resumption: re-invoking build-code on this file picks up every `not_started` and `failed` task automatically.

Manual follow-ups (2):
  1. Add STRIPE_KEY to Cloudflare [T-0024, discovered]
     a. Go to Cloudflare dashboard > Workers & Pages > your-app > Settings > Variables
     b. Click 'Add variable'
     c. Name: STRIPE_KEY, Value: from Stripe dashboard > API keys
     d. Click 'Encrypt' then 'Save'

  2. Run database migration [T-0023, planned]
     a. Run `npx drizzle-kit push`
     b. Verify tables created with `npx drizzle-kit studio`

Run `/run-task-followups` for interactive walkthrough with step-by-step guidance.
```

Do not write this summary to any file.

### 6. Output handoff block

After the summary, always output:

```
Next steps:
```

Then run:
```bash
python3 ~/.dotfiles/claude-code-shared/scripts/shared/print-skill-next-steps.py build-code
```

Append that output under the Next steps header. Do not hardcode skill names.

### 7. Offer to push and open a PR

**Skip this step entirely if `local_only: true` is set at the task file root.** Do not ask the user about pushing, do not run gxpush, and do not open a PR. Print this note in place of the push prompt: `"local_only: true — push and PR skipped."` Then proceed directly to the learning-capture block.

After printing the summary, ask the user: **"Push and open a PR?"**

If the user says yes (or any affirmative), proceed:

#### a. Generate a PR description

Gather context:
- Current branch: `git rev-parse --abbrev-ref HEAD`
- Commits on branch: `git log main...HEAD --oneline`
- Diff (truncated to first 300 lines): `git diff main...HEAD | head -n 300`
- Linear ticket: extract the first `[A-Za-z]+-[0-9]+` pattern from the branch name (uppercase). This is optional — many projects don't use Linear. If a ticket is found, check CLAUDE.md or `.claude/` config for a Linear workspace URL. If one is present, include `Linear Ticket: [TICKET](<workspace-url>/issue/TICKET)`. If no workspace URL is configured, include the ticket ID as plain text only. If no ticket pattern exists in the branch name, omit this line entirely.

Then write the PR description in this exact format:

```
### <short descriptive title>
<Linear ticket link, if found>

<2-3 sentences: what was broken or missing, and what this PR does to fix it>

**Changes:**
<bullet list of key code changes — skip test files unless they are the point>
```

Rules for the description:
- Under 250 words
- No Testing section, no other sections
- No em dashes — use periods or commas only
- Concise, no run-on sentences

**Browser verification summary line:** If `browser_run` is non-null and any task in the run had a `browser_verify` outcome, append this one-liner to the end of the PR description body:
```
<N> expected, <N> needs_eyes
```
Where the two counts are the totals across all tasks in this run. Omit if `browser_run` is null or no task had `browser_verify`.

#### b. Push and create the PR

Before pushing, check for unexpected file deletions. A file untracked with `git rm --cached` also counts as a deletion. List the deletions on the branch with `git diff --name-only --diff-filter=D main...HEAD`. gxpush may also commit pending changes, so list those too. Use `git diff --cached --name-only --diff-filter=D` for staged deletions and `git diff --name-only --diff-filter=D` for unstaged ones. Compare each deleted path with the deletions that this run's tasks call for in their description or acceptance criteria. A deletion is unexpected when no task explains it. One example is a whole directory of previously committed files that was untracked to keep new files out of history. If any deletion is unexpected, do not push. Show the user the unexpected paths and ask how to proceed. The usual fix is to restore them from `main`. If every deletion is explained, continue.

1. Run `~/.dotfiles/.scripts/gxpush --pr --auto` via the Bash tool. The Bash tool has no interactive terminal. Without `--auto`, gxpush exits with "non-interactive terminal detected". `--auto` skips its prompts, so the user never sees them live.
2. After the Bash tool returns, print the full gxpush output verbatim to the user. This includes the STAGED, WILL ADD, EXCLUDED, and SECRETS sections so they can see exactly what was committed.
3. Return the PR URL to the user (gxpush prints it after `gh pr create` completes).

#### c. Record the fixing commit on completed code tasks

After the push returns, write the PR URL onto every `code` task this run marked `done`. Each task already carries its own `commit` from step 4e. That per-task SHA is what lets a downstream `reply` task (produced by `/pr-revise`) cite the exact commit that fixed its thread, so the reviewer gets one combined comment instead of a plan-then-commit pair.

For each `code` task now `done`: set `pr` to the PR URL from gxpush. Keep its existing `commit`. Only if `commit` is null, fall back to `git rev-parse HEAD`. Then write the task file. If the user declined the push, leave `pr` null. The per-task `commit` stays, but it is not on the remote yet, so the reply branch will fall back to a PR link or omit the reference.

<!-- learning-capture:start -->
Read and execute `~/.dotfiles/claude-code-shared/resources/learning-capture.md`.
This skill's slug is `build-code`.
<!-- skill-done: build-code -->
  - `/run-task-followups` — all tasks are done and FU-001 cleanup is ready
  - `/to-e2e-tasks` — want e2e coverage for the completed changes (optional)
<!-- learning-capture:end -->
