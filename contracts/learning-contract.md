# Learning Contract

**Format name:** Learning entry file (`claude-code-shared/learnings/unified-learnings.jsonl`)
**Schema:** `contracts/learning-schema.json` (schema_version: `"2"`, or `"3"` on rows carrying a requirement ledger)
**Writer:** `scripts/learning/log-learning.py` — the only path for writing entries; agents never write JSONL directly.

## Producers

All 30 shared skills. Plugin skills (caveman, chrome-devtools) are excluded.

- `skills/build-code/`
- `skills/cc-usage-analytics/`
- `skills/capture-idea/`
- `skills/ci-fix/`
- `skills/clean-scaffolding/`
- `skills/pr-code-review/`
- `skills/debug/`
- `skills/dispatch-tasks/`
- `skills/find-work/`
- `skills/grill-me/`
- `skills/grill-with-docs/`
- `skills/handoff/`
- `skills/how-to/`
- `skills/improve-agent-benchmarks/`
- `skills/improve-codebase-architecture/`
- `skills/improve-component/`
- `skills/improve-directory-structure/`
- `skills/improve-skill-benchmarks/`
- `skills/improve-skill-learnings/`
- `skills/investigate/`
- `skills/pick/`
- `skills/prototype/`
- `skills/register-skill/`
- `skills/relay/`
- `skills/retro/`
- `skills/pr-revise/`
- `skills/run-task-followups/`
- `skills/standup/`
- `skills/tasks-to-linear/`
- `skills/tdd/`
- `skills/vet/`
- `skills/tldr-tech/`
- `skills/to-e2e-tasks/`
- `skills/to-spec/`
- `skills/to-seed/`
- `skills/to-slices/`
- `skills/to-tasks/`
- `skills/worktree/`

New skills registered via `register-skill` are added to this list automatically.

## Consumers

- `skills/improve-skill-benchmarks/` — future consumer; reads `unified-learnings.jsonl`, applies `fix` candidates, and owns promoting recurring `other` cause_label values into named cause values.
- `skills/improve-skill-learnings/` — primary consumer; reads `unified-learnings.jsonl`, validates learnings via Haiku agents, and applies surviving `fix` candidates to their target files.

## Schema file

[learning-schema.json](learning-schema.json)

## Storage layout

```
claude-code-shared/
  learnings/
    unified-learnings.jsonl
```

Single append-only log. All records from all skills land in one file. Each line is a complete, schema-valid JSON object. Created on first write by `log-learning.py`. Committed to the dotfiles repo like all other shared artifacts.

## Record shape (schema_version: "2" or "3")

| Field | Type | Notes |
|-------|------|-------|
| `schema_version` | `"2"` or `"3"` | Server-injected as `"2"`. `update-learning.py` stamps `"3"` when it writes `requirements`. Both stay valid, so old rows need no migration. Callers must not supply. |
| `id` | UUID string | Server-injected. |
| `timestamp` | ISO-8601 UTC | Server-injected. |
| `dotfiles_sha` | string (commit SHA) | Server-injected. HEAD of the dotfiles repo when the row was logged. Callers must not supply. Never null. Not in the schema's `required`: older rows that omit it stay valid and are not backfilled. |
| `dotfiles_base_sha` | string (commit SHA) | Server-injected. Latest commit shared with main: `git merge-base HEAD origin/main`, or `git merge-base HEAD main` when there is no `origin/main`. Callers must not supply. Not in the schema's `required`: older rows that omit it stay valid and are not backfilled or inferred. |
| `dotfiles_dirty` | boolean | Server-injected. True when the dotfiles tree had uncommitted changes (the learnings file and change records are ignored). Older rows may hold null or omit it. |
| `type` | `"self"` or `"attribution"` | `self` = skill learning from its own run. `attribution` = cross-skill cause trace. |
| `reported_by` | skill slug | Skill that generated this record. |
| `improves` | skill slug or null | Skill whose behavior the fix targets (null if unknown). |
| `improves_type` | `"skill"` or `"agent"` | What kind of artifact `improves` names. |
| `cause` | string | Open vocabulary — see `learning-cause-vocabulary.json`. `"other"` requires a non-null `cause_label`. |
| `cause_label` | string or null | Required when `cause` is `"other"`. Snake_case free text. Null otherwise. |
| `problem` | string | What went wrong. |
| `why_missed` | string | Why the defect was not caught earlier. |
| `lesson` | string | Actionable rule or guideline. |
| `fix` | string or null | Concrete change that would prevent recurrence. Null if no actionable fix yet. |
| `evidence` | array | Each item: `{source, ref, quote}`. `source` is `"transcript"` or `"artifact"`. `ref` is stored machine-independent: log-learning.py rewrites a path under the dotfiles repo to repo-relative (`docs/seeds/x.json`) and any other home-directory path to `~/<rest>`. Run `scripts/learning/rewrite-evidence-paths.py` (dry run by default) to bring older rows to the same form. |
| `trace` | object or null | Attribution records only. Provenance pointers: `seed`, `tasks`, `task_id`, `pr`, `branch`. `seed` and `tasks` paths use the same machine-independent form as evidence refs. |
| `confidence` | `"confirmed"` or `"candidate"` | `confirmed` = verify-anchors.py (self) or artifact-grounding-judge (attribution) verified all anchors. `candidate` = weak but real anchors. An untargeted `candidate` row (`improves` null) is promoted to `confirmed` by the triage owner pass (`update-learning.py --confidence confirmed`) when it gets an owner with a grounded absence anchor and a passing independent judge. |
| `correction_kind` | string | Kind of mistake corrected: a key of `kinds` in `scripts/learnings-lane/correction_kinds.json` (`grounding`, `accuracy`, `completeness`, `coherence`, `scope`, `clarity`, `validity`, `process`) or `unsorted` when none fits. `log-learning.py` rejects a new row without it or with any other value. Not in the schema's `required`, so rows logged before the field existed stay valid. The capturing model picks it (`capture-learning`, `attribution-tracer`; `artifact-grounding-judge` passes it through unchanged). The pr-revise decision log has no model choosing a kind and sends `unsorted`, which the sorting pass picks up later. That pass is `scripts/learnings-lane/backfill_correction_kinds.py` (`propose`, then `apply --approve`), which writes through `update-learning.py --correction-kind`. Adding a kind means editing both the JSON file and the schema enum. |
| `status` | string (optional) | Lifecycle state. One of `captured`, `applied`, `stale`, `invalid`, `rejected`, `needs-human-review`, or `clustered:<issue#>`. See "Lifecycle status" below. Absent on a freshly logged row. |
| `merged_sha` | string (optional) | Commit SHA (7-40 lowercase hex) at which the fix merged. Set on `applied` rows. |
| `pr_url` | string (optional) | URL of the lane PR that resolved the learning (merged or closed). Set by the lane write-back, backfilled from `Learning-Ids` trailers on older rows. Lane rates count one PR per `pr_url`. |
| `applied_quote` | string (optional) | A short verbatim quote of text the interactive `/improve-skill-learnings` run added to the target file when it applied the learning: one line, 1-200 characters, not blank, no line break. Written by `update-learning.py --applied-quote <text>` in the same call that sets `status: applied`, so write-back can check it at `merged_sha` with `ledger_checks.quote_at_sha(quote, path, sha)`. The quote is the longest added line (trimmed, cut at 120 characters) of the learning's first applied requirement, and the run only stores it when it occurs in the new file. The row does not store the path; the target file is the one the lane commit changed for the learning. Absent on rows applied before this field existed and on rows that did not go through the interactive apply. |
| `applied_at` | string (optional) | ISO 8601 UTC time (`2026-11-17T18:30:00Z`, same shape as `timestamp`) at which the learning moved to `applied`. The interactive `/improve-skill-learnings` apply step stamps it through `update-learning.py --applied-at <iso>` in the same call that sets `status: applied`. Resetting a row to `captured` removes it. Absent on rows applied before this field existed: those are legacy, stay `applied`, and are never backfilled or modified. |
| `triaged_at` | string (optional) | ISO 8601 UTC time (`2026-11-17T18:30:00Z`, same shape as `timestamp`) at which the validator last triaged the row when its target was picked in `/improve-skill-learnings`. Stamped through `update-learning.py --triaged-at <iso>` after the user answers `y` to the target's triage summary; an `n` stamps nothing. A row with `triaged_at` inside the last 30 days is skipped by the next triage and an older one is triaged again. Absent on rows never triaged. |
| `pr_process_close` | boolean (optional) | True when that PR was closed for a process reason (label `process-close` or a close comment starting `[process]`). Such PRs are left out of the lane rates. |
| `reason` | string (optional) | The user's close comment explaining a rejection. Required when `status` is `rejected`. |
| `requirements` | array (optional) | Requirement ledger split out of the row's `fix` or `lesson`. Each item: `{requirement_id, text, source_quote}`, all non-empty strings, `requirement_id` unique within the row and never renumbered. Written once by `update-learning.py --requirements <json> --requirements-source fix\|lesson`; replacing it needs `--force-requirements`. Requires `requirements_source` and `schema_version` `"3"`. |
| `requirements_source` | `"fix"` or `"lesson"` (optional) | Which field of the row the requirements were split from. Required when `requirements` is present. |

## Lifecycle status

Written only by `scripts/learning/update-learning.py`, which validates the whole updated entry against `learning-schema.json` before writing. A failed validation writes nothing.

| Status | Meaning |
|--------|---------|
| `captured` | Valid and targeted; waiting for a fix. Also set after retargeting a misrouted learning. |
| `applied` | A fix landed. May carry `merged_sha`, the commit at which the fix merged (`--merged-sha <sha>`). |
| `stale` | Superseded by a newer learning. |
| `invalid` | Grounding failed, no file owns the fix, or the entry is incorrect. |
| `rejected` | The fix PR was closed unmerged by the user. Requires `reason`, the user's close comment (`--status rejected --reason "<text>"`). |
| `needs-human-review` | Automated runs gave up on this learning and a person must look. Not `captured`, so every selector that takes only `captured`/absent rows (the lane, `improve-skill-learnings`) skips it without a change. |
| `clustered:<issue#>` | Pulled into a cluster tracked by GitHub issue `<issue#>` (a positive integer, for example `clustered:123`). Excluded from per-skill runs until that issue resolves. |

**Rejected rule.** A `rejected` learning is never re-proposed. Every consumer that selects learnings to fix (per-skill batches, the interactive `improve-skill-learnings` run, write-back) must skip rows with `status: rejected`, and recurrence detection must not resurrect them. The `reason` stays on the row so a later reader can see why.

## Agents

**Self records** (`type: "self"`) — produced at end-of-run by skill tail blocks:

```
skill tail block (brief_evidence, trigger hint, verbatim anchors)
  → spawns capture-learning agent in the background
  → capture-learning drafts full entry (greps prep-transcript.py output only if anchors are missing)
  → verify-anchors.py --write checks each quote against the transcript deterministically
  → grounded=true: verify-anchors.py pipes entry to log-learning.py
  → grounded=false or no correction-event: write nothing
```

**Attribution records** (`type: "attribution"`) — produced after a root cause is confirmed:

```
skill (debug, pr-code-review) confirms root cause + fix
  → spawns attribution-tracer agent with issue_description, fix, transcript_path
  → attribution-tracer walks provenance chain, drafts record
  → attribution-tracer spawns artifact-grounding-judge with draft
  → grounded=true: judge calls log-learning.py
  → grounded=false: judge rejects, nothing written
```

`log-learning.py` injects `schema_version`, `id`, `timestamp`, `dotfiles_sha`, `dotfiles_base_sha` and `dotfiles_dirty` server-side before validation and append. Callers must not supply those fields. When HEAD, the commit shared with main or the tree status cannot be read from the dotfiles repo, it exits non-zero with an error naming the repo and appends nothing.

## Cause vocabulary

The `cause` field uses an **open vocabulary** defined in `learning-cause-vocabulary.json`. Use a named value when one fits. Use `"other"` with a `cause_label` for novel patterns. Recurring labels are candidates for promotion to named values — `improve-skill-benchmarks` owns that process.

## Enumerate-discrete-anchors rule

For any entry whose evidence aggregates or counts repeated events (e.g. `redundant_effort`, `backtrack`, or any "tried N times" observation), the `evidence` array **must list the discrete transcript anchors** rather than asserting a bare count.

Correct: `"Ran Glob for '*.jsonl' three times: first at step 2 ('no results'), again at step 5 ('no results'), again at step 8 ('found learnings/unified-learnings.jsonl')."`

Incorrect: `"Ran Glob for '*.jsonl' three times without finding the file."`

The count is derived as `len(anchors)` by the grounding judge. This keeps the judge in verification (not free counting) range.
