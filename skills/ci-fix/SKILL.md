---
name: ci-fix
description: Diagnose and fix CircleCI pipeline failures on the current branch. Pulls failing job logs via CircleCI MCP, applies all code fixes, verifies locally for non-hook-covered steps, and auto-pushes via gxpush. One shot per invocation.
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

# CI Fix

A one-shot skill that diagnoses CircleCI failures on the current branch, applies
all code fixes, and pushes. Semantic fixes are flagged in an inline summary for
post-hoc review. Run once per pipeline failure; re-invoke if a second wave of
failures appears after the push.

---

## Step 0: Auth gate

Before doing anything else, verify CircleCI MCP is available and authenticated.

The CircleCI MCP tool names vary by install. In claude.ai setups they are
usually `mcp__claude_ai_CircleCI__*` and are deferred, so they must be loaded
with ToolSearch before they can be called. Run ToolSearch with the query
`circleci` to resolve the real tool names, and use those names for every call
in this skill. Do not rely on a hardcoded prefix.

Then call the resolved `list_skills` tool. A transient gateway error from the
MCP proxy (for example a 502) is not an auth failure, so retry that call once.
The same single retry applies to every CircleCI MCP call in this skill. If the
call still fails, returns an auth error, or the tool is unavailable:

**Hard refuse. Print:**

```
ci-fix requires the CircleCI MCP server to be authenticated.

To fix:
  1. Open /mcp in a new Claude Code session.
  2. Select the CircleCI MCP server.
  3. Complete the OAuth flow.
  4. Return here and re-run /ci-fix.

Stopping — no changes made.
```

Do not proceed past this step until CircleCI MCP responds successfully.

---

## Step 1: Load the debug-failing-run playbook

Immediately after confirming auth, fetch the CircleCI MCP's own diagnostic
playbook so you follow its prescribed ordering throughout the run.

```
list_skills  →  find the skill named "debug-failing-run" (or closest match)
get_skill(skill="debug-failing-run")  →  read and internalize its steps
```

Keep this playbook active throughout Steps 3–4. If CircleCI MCP has no such
skill, continue without it — the steps below are the fallback ordering.

---

## Step 2: Detect branch and resolve project slug

**Detect current branch:**

```bash
git branch --show-current
```

**Resolve CI project slug** — check sources in this order:

1. Read `~/.dotfiles/claude-code-shared/resources/repo-policy.json`. Find the
   entry matching the current repo (match by remote URL via
   `git remote get-url origin`). If that entry has a `ci` field, use
   `ci.project_slug`.

2. If no `ci` field exists: read `.circleci/config.yml` in the project root.
   Extract the project slug from any `circleci.com` URLs or explicit slug
   references in that file.

3. If neither source yields a slug: **stop and report**:
   ```
   Could not resolve a CircleCI project slug for this repo.
   Add a ci field to repo-policy.json or confirm .circleci/config.yml exists.
   Stopping — no changes made.
   ```

The `ci` field shape in repo-policy.json is:
```json
"ci": { "provider": "circleci", "project_slug": "gh/org/repo" }
```

---

## Step 3: Query CircleCI for failing jobs

Use the resolved `project_slug` and `branch` to walk the pipeline.

**Query chain** (follow the debug-failing-run playbook ordering where available):

```
list_runs(project_slug, branch) → pick the latest run
  ↓
list_run_workflows(run_id)       → identify all workflows
  ↓
list_workflow_jobs(workflow_id)  → for each workflow, find FAILED jobs
  ↓
for each failing job:
  get_job(job_number)            → only if needed, see oversized note below
  get_job_logs(job_number)       → bounded log output, see oversized note below
  list_job_tests(job_number)     → optional, see note below
```

Collect all failing jobs before moving to Step 4. Do not fix one job at a time
in isolation — gather the complete failure picture first, then diagnose together
to avoid conflicting fixes.

**Oversized output:** `get_job` and `get_job_logs` can exceed the token limit.
Prefer bounded calls: pass step numbers and `tail_lines` to `get_job_logs` and
`list_job_tests` where the tool accepts them. `get_job` returns every step's
full command, so call it only for details the bounded calls cannot give you,
such as the step numbers themselves.
When the tool saves the output to a file, do not read the whole file. Use `jq`
on the saved file to pull out only the failing step and its error message.

**Step metadata caveat:** A step's `exit_code` and `outcome` fields can disagree
with its log. In one Playwright job, the step reported `exit_code=0` and
`outcome='succeeded'` while its log showed 2 test failures and exit code 1.
Treat those fields as a hint. Before declaring a step passed or failed, read
that step's log with a bounded `get_job_logs` call. You do not need to read the
log of every step, only the steps you are making a claim about. If the log is
unavailable, report that step's status as unconfirmed rather than passed.

**list_job_tests caveat:** For frontend (vitest) jobs it can return large DOM
dumps with no usable error. If the first result looks like that, skip it and
reproduce the failure locally instead.

**If no runs are found** for the current branch: stop and report that no
CircleCI run was found for branch `<branch>`. The user may need to push first.

**If all jobs pass**: print "All jobs passing on <branch> — nothing to fix."
and stop cleanly.

---

## Step 4: Diagnose each failure

For each failing job, classify the failure type from the logs:

| Failure type | Signals |
|---|---|
| **lint** | ruff, biome, flake8 violation output |
| **type error** | pyright, mypy, TypeScript tsc error |
| **test failure** | pytest FAILED / ERRORS, vitest test name + assertion |
| **migration check** | django check --deploy, migration consistency errors |
| **build/config error** | pip-compile hash mismatch, nextjs build error, missing env |
| **dependency error** | pip install failure, npm ci failure |
| **snapshot/tracking gate** | vitest snapshot mismatch, biome-errors rule count drift, coverage threshold breach |
| **other** | anything that doesn't fit the above |

Build a diagnosis summary before touching any code:

```
Job: <job_name>
Type: <failure_type>
Root cause: <one sentence>
Fix approach: <what to change>
Mechanical? <yes/no — mechanical means the fix is deterministic: e.g. auto-fix lint, regenerate lockfile>
```

A fix is **semantic** if it changes test logic, business logic, build
configuration decisions, or migration files. A fix is **mechanical** if it is
deterministic and reviewable without context (auto-fixable lint, type annotation
insertion, lockfile regeneration).

**Time-bomb check:** If a test fails in CI but passes on older runs, or the
failure depends on the date, look for wall-clock-dependent fixtures. A common
case is a fixture date equal to today (for example `due_date`) while the code
under test rejects or disables dates before `Date.now()`. Compare fixture
dates against today's date before assuming the code is broken.

---

## Step 5: Apply fixes

Fix all failing jobs in a single pass. Do not commit or push until all fixes are
applied and verified.

**Hard rule: never weaken a gate to pass CI.** Do not update snapshots,
tracking lists, rule configs, or thresholds to absorb a new failure. Fix the
source code that caused the violation. A snapshot update that changes expected
counts or adds a rule to a tracking budget is not a fix. It buries the failure.

Example: if biome-errors.test.ts fails because a new rule (e.g.
`noNonNullAssertion`) has violations, find and fix the violating code. Do not
add the rule to `BIOME_RULES_TO_TRACK` with a nonzero count. Do not update the
snapshot to accept "new untracked rules."

**Fix approaches by type:**

- **lint**: Apply the auto-fix command for the linter if available (ruff check
  --fix, biome check --apply), then manually fix any remaining violations.
  For `noUselessFragments`, first confirm the fragment is cosmetic. If the
  immediate parent calls `React.Children.only()` or otherwise requires a single
  child, as Formik can, removing the fragment may break the render. In that case
  keep it and add a targeted `biome-ignore` comment that states the reason. This
  is a narrow exception to the hard rule above, so flag it as semantic.
- **type error**: Add or correct type annotations, fix import paths, adjust
  signatures.
- **test failure**: Fix the code under test OR (if test expectations are wrong)
  fix the test. Prefer fixing production code first; fixing tests is semantic.
- **migration check**: Fix model definitions or generate the missing migration.
  Migration generation is semantic — flag it.
- **build/config error**: Fix the config, regenerate lockfiles (pip-compile),
  update env variable references.
- **dependency error**: Update the requirements or package files.
- **snapshot/tracking gate**: Find the source violations that caused the gate to
  trip. Run the relevant linter or checker to list violations. Fix each violation
  in the source code. Confirm the gate passes with the original snapshot/config
  unchanged. If the violation count is small (under ~10), fix all of them. If
  large, stop and report. The gate likely shifted due to a config change, not
  this branch's code.
- **other**: Apply judgment; flag as semantic.

**Multi-job conflicts:** If two jobs suggest contradictory fixes, resolve the
conflict before applying. Note the resolution in the final summary.

---

## Step 6: Local verification

Run local verification only for CI steps that existing hooks do not cover.

**Existing hooks already cover (DO NOT re-run these):**
- Lint (ruff, biome, flake8) — covered by `lint-edited-file.sh` (edit-time)
  and `.pre-commit-config.yaml` (commit-time)
- Format (black, biome format) — same hooks

**Run these locally before pushing:**

| Failure type fixed | Verification command |
|---|---|
| Python test failure | `python -m pytest <affected test file(s)> -x` |
| Type error (Python) | `pyright --level error -p pyrightconfig-ci.json --pythonpath .venv/bin/python <affected file(s)>` (run from repo root) |
| Type error (TS) | `npx tsc --noEmit` in the frontend workspace |
| Frontend test failure | `pnpm exec vitest run <affected test file(s)>` |
| Migration check | `python manage.py migrate --check` and `python manage.py check --deploy` |
| Migration rollback | `python manage.py migrate <app> <prev_migration>` then forward again |
| Nextjs build error | `npx next build` (only if the failure was in the build step) |

Use the repo's own package runner (for example `pnpm exec`) rather than `npx`
when the repo uses pnpm. `npx vitest` can print nothing in such repos. Avoid
GNU-only commands such as `timeout`, which is missing on macOS by default.

Where possible, reproduce the exact CI step that failed (same config file,
flags, and interpreter), taken from the job logs or `.circleci/config.yml`. If
the CI command differs from the table above, prefer the CI command.

**Biome version preflight:** Before running biome locally to reproduce a CI
lint or format error, compare its version to the one pinned in the lockfile.
A symlinked `node_modules` in a worktree can resolve a different version than
CI installs.

```bash
pnpm exec biome --version
grep -n '@biomejs/biome' pnpm-lock.yaml
```

If the job logs show the version CI used, compare against that instead. If the
versions differ, stop the local biome run and do not act on its output, since
it can report false format errors. Treat the CI log as the source of truth and
note the mismatch in the Step 8 summary.

**Next build preflight:** Before running `next build` in a worktree, check
whether `node_modules` is symlinked, at the repo root and in the frontend
workspace.

```bash
test -L node_modules && echo "node_modules is symlinked"
```

If it is, warn that a Turbopack build is likely to crash on the symlink. Skip
the build instead of debugging that crash, and record the skip and its reason
in the Step 8 summary. As with the Python preflight below, a skip does not
block the push, but it is not a pass. If the skipped build covers a fix, mark
that fix as unverified.

**Python preflight:** Before running pytest, check that the worktree has a venv
with the interpreter the repo requires. That may be Python 3.14, so confirm the
version from `.python-version` or the CI image.

```bash
.venv/bin/python --version
```

If the venv is missing or on the wrong version, do not fall back to system
python. It can fail with import errors such as `ModuleNotFoundError` for
`annotationlib`, which say nothing about the fix. Skip pytest and record the
skip and its reason in the Step 8 summary. A skip does not block the push, but
it is not a pass. If the skipped tests cover a semantic fix, mark that fix as
unverified.

Run only the verification commands relevant to the failure types you fixed. If
verification fails: **stop. Do not push.** Print:

```
Local verification failed for <step>.
Output:
  <command output>

Fix the above before pushing. Re-run /ci-fix after resolving.
```

If all relevant verifications pass (or there are no non-hook-covered steps),
continue to Step 7.

---

## Step 7: Push

Push via gxpush with the `--auto` flag, which handles staging, secret scanning,
commit message generation, and push:

```bash
~/.dotfiles/.scripts/gxpush --auto
```

Do not stage files manually or construct a commit message — gxpush --auto owns
that.

If gxpush exits non-zero: stop and surface the full output to the user. Do not
retry automatically.

**Post-push check:** Scan the combined output (stdout and stderr) of gxpush
for the text `has multiple values`. Git prints this when a branch has
duplicate `branch.<name>.remote` or `branch.<name>.merge` entries. If it
appears, report the warnings to the user immediately, even if the push
succeeded. Duplicate entries can make a later native `git push` fail with
"multiple upstream branches".

Suggest that the user inspect the entries with
`git config --get-all branch.<name>.merge`, remove them with
`git config --unset-all branch.<name>.merge` (same for `.remote`), then
re-set the upstream with `git branch --set-upstream-to`. Do not run the
cleanup for them.

---

## Step 8: Inline summary

After a successful push, print a structured summary.

**Format:**

```
CI Fix — <branch> — <N> job(s) fixed

Mechanical fixes (M):
  - <job_name>: <one-line description> [e.g. "ruff: 3 unused imports removed"]
  - <job_name>: <one-line description>

Semantic fixes (S) — review recommended:
  - <job_name>: <one-line description>
    Diff:
      <minimal diff snippet showing what changed>
    Reasoning: <why this fix was applied>
```

If there are no semantic fixes, omit that section. If all fixes are semantic,
omit the mechanical section.

---

<!-- learning-capture:start -->
Read and execute `~/.dotfiles/claude-code-shared/resources/learning-capture.md`.
This skill's slug is `ci-fix`.
<!-- skill-done: ci-fix -->
<!-- learning-capture:end -->
