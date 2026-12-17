---
name: to-seed
description: Distill the current conversation or grill session into a standardized JSON IR (seed) and save it to docs/seeds/. Use when user wants to capture decisions and context from a conversation before moving to /to-spec, /to-tasks, or /prototype.
argument-hint: "[optional: path to a handoff doc that carries a base seed to merge into, or an existing seed to update in place]"
model: sonnet
effort: high
invokedBy: human
---

# To Seed

Distill the current conversation into a structured JSON seed file. Works standalone from any conversation — not grill-only. No content-forking prompts, no theme prompts, no dir-confirm, no context-loader.

## Input modes

to-seed has three ingest modes. Detect which one applies before doing anything else.

- **Mode 1 — conversation (default):** No handoff path was passed in ARGUMENTS, the user did not name an existing seed to update, and the conversation did not load or resume an existing seed file. Synthesize a fresh seed from the live conversation (standalone or a grill session). This is the common case.
- **Mode 2 — handoff merge:** A handoff doc path was passed in ARGUMENTS. This is the return trip after open threads were resolved in a separate grill session. Read the handoff, parse the embedded base seed path out of it, load that base seed as the merge foundation, then fold the current conversation's resolutions on top. See step 2b.
- **Mode 3 — in-place update:** The user names an existing seed file path (in ARGUMENTS or the conversation) and asks to update or merge into it, or the conversation loaded or resumed an existing seed file with no handoff (e.g. a grill-me resume that read `docs/seeds/<file>.json`). Use that file as the base for the step 2b merge and write the result back to the same path. In the resumed case the user never named the path, so unless they asked for an in-place update, confirm the seed path in one line before overwriting. If several seeds were loaded, ask which one is the base. A seed read only as reference does not trigger Mode 3; use Mode 1. If the path does not exist, ask the user. Do not create it. Grounding and verification (step 3) run unchanged.

Mode 2 is additive: it reads the handoff AND the current conversation, then merges both onto the base seed. The handoff is the only artifact the user carries — the base seed path lives inside it, so in Mode 2 the user never passes a seed path directly.

## Process

### 1. Branch sanity-check (the only routine prompt)

Skip the question when the target branch is already settled. If the user named a branch, `git switch` to it (same failure rule as Option 2). In Mode 3 with no branch named, stay on the current branch, where the seed file lives. If the seed is not in the current working tree, ask which branch holds it. Still run gxcheck.

**gxcheck pre-flight:** Before asking the user, run `~/.dotfiles/.scripts/gxcheck` and surface its output as a brief status block (e.g. `Branch check: OK: branch looks clean`). This is advisory only — the skill continues regardless of the output.

Run `git rev-parse --abbrev-ref HEAD` to get the current branch. Then ask ONE question using `AskUserQuestion`:

```
Where should this seed go?
1. Current branch: <branch-name>
2. Switch to an existing branch
3. Create a new branch (feat / fix / spike)
```

- **Option 1**: continue on the current branch.
- **Option 2**: ask "Branch name?" — run `git switch <name>`. If the switch fails (dirty working tree), tell the user to commit or stash first and stop.
- **Option 3**: propose `feat/<slug>`, `fix/<slug>`, or `spike/<slug>` derived from the conversation topic. Let the user accept or type a custom name. Run `git switch -c <branch-name>`. If the switch fails, stop and tell the user.

This is the **only** interactive prompt before the pipeline gate. Do not ask about content, theme, output directory, or anything else.

### 2. Synthesize the seed JSON

Read the full conversation. Distill it into a seed object. The field set is inlined below so you do **not** need to open `contracts/seed-schema.json` on a normal run — deep-read that file only if you are unsure about a specific field's nested shape or an enum's allowed values.

**Required (always present):** `schema_version` (`"4"`), `producer`, `source`, `title`, `slug` (kebab, ≤40 chars), `created` (ISO 8601), `summary` (one paragraph), `decisions` (string[]), `open_threads` (object[] `{id, text, first_seen_iteration}`), `next_action` (single string), `status` (`ready`|`draft`).

**Written later in the pipeline:** `iteration` (int), `disposed_threads` (object[] `{id, text, disposition, iteration}`), `verification` (stamp — step 3d).

**Optional (omit when the conversation has no relevant content):** `deferred` (object[] `{text, rationale, context, source_seed}`), `out_of_scope` (object[] `{text, rationale}`), `problem_statement`, `solution`, `evidence` (string), `success_metrics` (string[]), `user_stories` (object[] `{actor, feature, benefit}`, min 5 if present), `implementation_decisions` (string[]), `testing_decisions` (string[]), `risks_and_tradeoffs` (string[]), `further_notes` (string[]), `condensed_from` (string[]), `provenance` (object `{pr_url, head_branch, items[]}`).

**Pass-through: `provenance` block.** When the invoking context (e.g. the `pr-revise` skill) hands you a
`provenance` block in ARGUMENTS, copy it verbatim onto the seed under the `provenance` key. Do NOT
synthesize, reshape, or drop it — it carries PR thread ids that downstream skills (`relay`) key on, and
its shape is fixed by `seed-schema.json` (`pr_url`, `head_branch`, `items[]` with `thread_id`,
`thread_id_type`, `final_class`, `disposition`). Omit the key entirely when no provenance block was passed.

Required fields are always present. Optional fields are omitted when the conversation contains no relevant content.

**Synthesis rules:**
- Never fabricate content. Only include what the conversation explicitly contains or implies. Grounded sources are what the user said or accepted in the cleaned transcript, plus ARGUMENTS wording. These are not grounded on their own: injected project instructions (e.g. CLAUDE.md), illustrative examples inside questions, text read from an image or screenshot, and assistant or subagent claims the user never confirmed. Before drafting, tag each candidate decision in your working notes as user-stated, assistant-proposed, or image-derived. When a handoff or base seed is loaded, also note whether each decision was locked there or made in this session. A rule that this session narrowed, widened, or changed counts as an in-session decision. Do not label it as locked by the handoff or base seed. Cite the in-session user turn that changed it. These tags are a drafting aid, not a seed field. An assistant proposal that a later user turn explicitly accepted counts as user-stated. Only user-stated items go in `decisions` or `implementation_decisions`. ARGUMENTS wording counts as user-stated. An item grounded in ARGUMENTS cites ARGUMENTS instead of a user turn, and every user-turn confirmation rule below accepts that citation. Codebase claims in ARGUMENTS still need the source check. If you proposed a refinement and told the user it is unconfirmed, and no later user turn accepted it, route it to `open_threads` at synthesis time, not `implementation_decisions`. Do not wait for the verification panel to catch it. `status` stays `draft` while such a thread remains. Keep assistant-proposed and image-derived items marked unverified until you check them against source, and route them as the grounding pass says.
- Do not invent `user_stories` or `success_metrics` to fill optional limbs when the conversation is not feature-scoped.
- **Tie each decision to a user turn, and check names and facts against source.** Before writing a decision, find the user turn that made or explicitly accepted it. A decision the conversation only implies does not count as confirmed. Cite that turn in the decision text with a short verbatim quote of the user's own words, so reviewers can check it. A turn reference alone is not enough. If the confirmation is a bare reply such as "yes", quote it along with enough of the question it answered to show what the user accepted. Take the decision's content from the confirm question the user actually answered, in its full scope. If that question listed two items, the decision covers both. A later assistant recap or closing summary does not narrow or override it. Only a later user turn can change it. Apply this in the Mode 2 merge (step 2b) too, where a grill session's closing recap is the easy thing to copy. Check turn order too. When a decision credits the user with accepting a plan that an assistant or subagent proposed, the quoted user turn must come after that proposal. A user message sent before the plan existed cannot confirm it. If no later user turn confirms the plan, put the item in `open_threads`. Silence, or the user moving on to another topic, is not acceptance. If the assistant recommended something and the user never accepted it, do not record it as a decision. Mark it as an assistant recommendation in the relevant thread or risk text. Copy identifiers (command names, slugs, file paths, flags, function names) exactly as they appear in source, not as they were paraphrased in chat. Grep each existing identifier verbatim before writing it into the seed. Watch for renamed or suffixed forms, where chat used a short name but source uses a longer one (e.g. `/deploy` vs `/deploy-v2`). If the grep finds no match, use the form source has, or mark the identifier unverified. An identifier the user decided to create will not exist yet. Record it as the user named it. Before stating a codebase fact or a library or framework default, grep the code or check the docs. If the source contradicts a claim from the conversation, use the source value and note the conflict. If you cannot check a claim, mark it unverified (see the grounding pass).
- **Quote diff claims from the full diff output.** When the seed says what a diff, commit, or branch comparison changed, first read the full diff output. A truncated view, a `--stat` summary, or a chat paraphrase is not enough. Quote the changed lines the claim rests on. Do not say a diff "only" adds or changes one thing unless the full output shows no other change in that scope. If you saw only part of the diff, re-run it in full, or mark the claim unverified.
- **Brace shell variables.** In shell commands you run while drafting or grounding, and in shell snippets you write into the seed, write variables as `${VAR}`, not `$VAR`. This matters most when a colon or other text follows the name. zsh reads `$VAR:x` as a modifier, so `$VAR:path` can mangle a path, for example in a `git show <rev>:<path>` lookup. If a lookup fails on an odd-looking path, check the variable expansion before you conclude the file is missing.
- **Derive counts from the draft's own list.** When the draft states a count of items it also lists (e.g. "N code paths"), count the listed items and use that number. Do not copy a count from the session. If a session figure disagrees with the list, re-check the list against source, then fix the count or the list. If the draft states a count without listing the items, mark that figure unverified unless you checked it against source.
- **Keep each coverage claim tied to its source finding.** When several investigator or subagent reports describe test coverage, build each coverage claim from the finding that stated it, and cite that finding. Do not merge facts about different test files, suites, or components into one statement, even when the reports place them side by side. For example, a setup detail one report gives for one test file does not carry over to tests in another file. If no single finding supports a combined claim, split it into separate claims, one per source, or mark it unverified.
- **Test universal claims against every path.** When the draft says all, every, or always (e.g. "all updates go through X", "every caller passes Y"), treat the claim as a hypothesis until you check it. Before the verification stage, cross-check it against every investigator or subagent finding. Also check every code path the conversation or source surfaced that changes the same state. If any path bypasses X or skips what X does, name it as an exception in the claim, or narrow the claim. If you cannot check every path, mark the claim unverified and route it as the grounding pass says. If a bypass changes what gets built and no user turn decided how to handle it, file an open thread.
- **Drop assistant proposals the user declined.** If the assistant or a subagent proposed an item, such as a counter-argument, follow-up, or extra check, and the user declined it (e.g. "out of scope", "no followups", "skip that"), drop it from the seed. Do not carry it into `risks_and_tradeoffs`, `open_threads`, `further_notes`, or a revisit trigger. This rule outranks the "mark it as an assistant recommendation" fallback above, which covers proposals the user never answered. Two exceptions: if the user stated the item as a scope exclusion, it may go in `out_of_scope` with the user's own rationale. If it was a tracked thread, record it as `rejected` in `disposed_threads`.
- **Record rejected alternatives with the decision.** When the conversation weighed two or more options for a design choice and a user turn settled on one, put each rejected option and the stated reason for rejecting it in that decision's text (e.g. "one combined query, not two separate queries, because ..."). Downstream readers need this so they do not re-propose the option that lost. This differs from the declined-proposal rule above, which covers side items such as follow-ups or extra checks, not the losing options of a decision. Only record a rejection that a user turn made or accepted, with the usual citation. If only an assistant or subagent turn ruled an option out, treat it as unconfirmed and route it as the grounding pass says.
- `decisions` must be concrete resolved statements, not restatements of the conversation. Every decision someone reached belongs here.
- **Carry or dispose the branch choice.** If the conversation raised which branch the work goes on (an existing branch, a new branch name, or a stacked or base branch), the seed must account for it. If a user turn settled it, record it in `decisions` with the usual user-turn citation. Otherwise route it like any other thread: `open_threads` if still undecided, or `disposed_threads`, `deferred`, or `out_of_scope` if the user disposed of it. Do not drop it silently. The step 1 answer about where the seed file goes is not this choice unless the user said the work goes there too.
- `open_threads` holds **genuine unresolved JUDGMENT only** — questions where the answer changes what gets built and no consensus was reached. It must be empty when everything is decided. Each entry is an object `{id, text, first_seen_iteration}`. Assign a stable id (e.g. `ot-001`, `ot-002`) that never changes, even after disposal.
- `disposed_threads` is the lock list of threads that were disposed during this or any prior session. Each entry is `{id, text, disposition, iteration}` where disposition is `decided`, `deferred`, or `rejected`. This list is immutable once written — entries are never removed. A thread the user accepted and later replaced with a newer choice is `decided` (superseded), not `rejected`. `rejected` means the user turned it down. Before assigning `decided`, find the user turn where the user accepted that option. If no such turn exists and the user declined it, use `rejected`, even if the option was discussed as a candidate. If the user neither accepted nor declined it, the thread is not disposed and stays in `open_threads`.
- **Carry caller-confirmed dispositions into `disposed_threads`.** When a calling skill (e.g. `pr-revise`) passes a `provenance` block, mint a `disposed_threads` entry for each item the user confirmed at the caller's HITL gate as non-actionable. Do not leave this for the personas to catch. A confirmed `false_flag` (claim refuted, no change) maps to `rejected`. Set `id` to the item's `thread_id`, `text` to the item's excerpt or claim from ARGUMENTS, and `iteration` to the seed's current iteration. Skip `unverified` and unconfirmed items. Skip items that still carry a `fix`, such as a `false_flag` the user accepted a change on anyway. For other dispositions with no clear mapping (e.g. `not_an_escape`), do not mint an entry. Do not re-list a user-confirmed item as an open risk or a "confirm with the user" step. The `provenance` block itself is still copied verbatim.
- `iteration` is an integer tracking how many grill/verification cycles this seed has gone through. Start at 1 for fresh seeds.
- **Decided-but-conditional implementation details are NOT open threads.** If something was decided (e.g. "use Registry API if jsonschema >=4.18, else RefResolver"), it is a decided implementation detail. Put it in `implementation_decisions` or in a task's acceptance criteria. Do NOT file it as an open thread just because it has a conditional.
- **Version schemas in place unless old data needs the old file.** If a decision versions a schema or contract that already has an internal version field (e.g. a `schema_version` const), record it as an in-place bump. Only record a new version-suffixed file (e.g. `foo-v2.json`) when live old-version data must keep validating against the old file.
- **Record the full call contract for reused hooks and utilities.** If a decision says a new call site uses a hook, utility, or function "the same way <file X> does," read the reference call site and the callee's contract, then state the exact arguments file X passes. If an argument is intentionally omitted, say so and say why. Likewise, when a decision records a component's props or signature, also record the agreed layout and behavior (e.g. arrangement, labels, behavior on small screens).
- **List every gating flag when state is re-keyed to an entity.** If a decision re-keys or re-scopes state to an entity (query keys, cache keys, or store slices keyed by company, user, or tenant), list every flag or derived value that gates that state and say whether each resets on entity switch. For example, a hydration fix that re-keys the query must also say whether `isHydrated` resets. If the conversation did not settle how a flag resets, note it as an unverified gap in `risks_and_tradeoffs`.
- **State tracked display state as an invariant.** If a decision says derived or display state tracks a value, state it as an invariant that holds after every path that changes the value, not only the path discussed. Name the known paths if the conversation surfaced them.
- **Record both states of a feature flag.** If a decision or risk concerns behavior behind a feature flag, check the gating in code. Record the expected behavior with the flag on and with it off. If the conversation did not settle the off-state behavior, route it like any other unverified gap (see the grounding pass).
- **Check foreign keys and delete receivers before closing a delete-survival claim.** Before you record a decision or resolve a thread that says data survives a delete, check the foreign key (FK) relationships between the deleted record and that data. Note each FK's on-delete behavior (e.g. cascade, set null, protect). Also check the signal receivers or hooks that run when that record is deleted (e.g. pre-delete or post-delete handlers). Also check any database triggers that fire on that delete, such as trigger rules declared on the model or added in migrations. To find them, grep for the trigger's name, the model name, or the trigger library's identifiers. Do not put SQL keywords or SQL body text in the grep pattern, because a command hook may block a pattern that looks like destructive SQL. A receiver or trigger can delete or change that data even when no FK cascades, so an FK check alone does not close the claim. If you cannot check them, mark the claim unverified and route it as the grounding pass says.
- **Record side effects of shared code on out-of-scope surfaces.** If a decision changes a shared function, component, or utility, its other callers may sit outside the change scope. When the conversation or code inspection surfaced such callers, record the effect on each one. If the user accepted the effect, put it in `risks_and_tradeoffs`. If whether to handle it is undecided, put it in `open_threads`. This does not require an exhaustive caller audit.
- **Carry every run precondition.** When the seed asks for an operation to be run (e.g. a rebuild, migration, or backfill), list in `further_notes` every precondition for running it that a loaded handoff or the conversation states. Examples include a required sign-in, machine or network state, or a rule that the run cannot resume after an interruption. Do not keep only the first or most prominent one. A precondition already stated in a decision does not need repeating. The same applies beyond operations to run. When the user attaches a precondition to a decision or a comparison claim, put it in that item's text in the user's own words. Do not drop or paraphrase it. For example, a user may say scores can be compared only while the benchmark version, models, and judges stay fixed.
- **Gloss jargon in plain English.** When a decision, open thread, or risk names an internal mechanism, component, or term of art that the user may not know (e.g. a queue file, a startup hook, a pipeline stage name), add a short plain-English gloss of what it does the first time it appears. Keep the identifier itself exact, as the identifier rule above requires, and put the gloss beside it. Apply the same rule to open threads printed at the pipeline gate, so the user can decide on them without asking what a term means.
- `next_action` is singular — the most important next step, not a list.

**Thread classification (required before writing):**

Before writing the seed, route every thread from the conversation through exactly one of three gates:

1. **RESOLVE → `decisions[]`**: A judgment was reached during this session. Write it as a concrete resolved statement.
2. **DEFER → `deferred[]`**: Real work that is consciously set aside for a later effort. Write it as `{text, rationale, context, source_seed}` with enough context to resume independently.
3. **REJECT → `out_of_scope[]`**: Explicitly excluded from scope. Write it as `{text, rationale}` so to-tasks can use rationale as a negative guard. `out_of_scope` holds only exclusions the user stated or confirmed in the transcript. An exclusion or carve-out that only an assistant or subagent turn proposed does not qualify, even when it seems implied. Put it in `further_notes` instead.

Nothing stays undecided. If a thread truly cannot be resolved, it must exit via DEFER (if worth doing later) or REJECT (if not). The only exception: a genuinely open judgment that the user explicitly says needs another grill session belongs in `open_threads`.

**Calling-skill drafting rules:** A calling skill (e.g. `pr-revise`) may pass drafting rules in ARGUMENTS that mark named items as undecided, such as "keep open", "not decided", or "discuss item". Before routing an item through RESOLVE, DEFER, or REJECT, check ARGUMENTS for such a rule naming that item. If one exists, put the item in `open_threads`, not `decisions[]` or `deferred[]`. A stated lean (e.g. "lean keep-local") is not a decision. Record it in the thread text. This rule outranks the default exit rule above, so `status` becomes `draft`. Exception: if a later transcript turn clearly decides the item, that decision may win. If it is unclear which item the rule names, keep the item open and say so in the thread text.

**Security and abuse-prevention gaps:** A thread about captcha, rate limiting, auth hardening, or similar may exit via DEFER or REJECT only if the conversation shows two things. First, the actual enforcement path was checked (server vs client, real check vs feature flag). Second, the user explicitly accepted the residual risk. If either is missing, the thread stays in `open_threads`. When both are present, the DEFER or REJECT rationale must record them.

**Status derivation (required):**

After routing all threads, derive `status`:
- `"ready"` if `open_threads` is empty (all judgments resolved).
- `"draft"` if `open_threads` is non-empty (genuine unresolved judgment remains).

**Disposed-id lock list (required before verification):**

After routing all threads, extract the ids from `disposed_threads`. This is the lock list. It is minted here, before any adversary agent spawns, so agents cannot re-raise a disposed thread under any name.

**Provenance fields (Mode 1):**

Set `producer: "to-seed"`. Set `source: {"type": "session", "ref": null}` for fresh seeds generated from a conversation.

### 2b. Merge a base seed (Modes 2 and 3)

Run this step in Mode 2 and Mode 3. Skip it entirely in Mode 1. In Mode 3 there is no handoff: the named seed is the base, so start at reading the base seed.

1. Route the handoff path through resolve-ref.sh before reading (see `resources/resolve-ref-pattern.md`): Run `bash ~/.dotfiles/claude-code-shared/scripts/scaffolding/resolve-ref.sh $(basename <handoff-path>)`. On archive hit (output starts with `ARCHIVE:`), use the extracted content. On not-found (exit non-zero), surface the diagnostic and ask "Continue anyway?" — bypass rebuilds context from conversation.
2. Read the handoff doc (active path or archive content from step 1).
3. Find the machine-readable seed-context block inside it (a fenced ```json block under a `## Seed Context` heading). Parse out `base_seed` (the path to the original seed file). If there is no seed-context block, look for a single `docs/seeds/*.json` path in the handoff text and use it. If there is none or more than one, ask the user for the base seed path. Do not fall back to Mode 1.
3. Read the base seed JSON. This is the merge foundation — it carries every decision and field from the original session, so nothing from that conversation is lost.
4. Synthesize the current grill conversation's resolutions, then merge onto the base seed:
   - Apply thread classification (step 2 above) to ALL threads — from both the handoff and the current conversation.
   - Move every now-resolved thread from `open_threads` into `decisions` as a concrete resolved statement.
   - Route deferred items to `deferred[]` and rejected items to `out_of_scope[]`. A new `out_of_scope` entry must be an exclusion the user stated or confirmed in the transcript. If only an assistant or subagent turn proposed a carve-out, put it in `further_notes` instead.
   - Leave any still-unresolved threads in `open_threads`.
   - Append any genuinely new decisions surfaced during the grill.
   - When a new decision revises or replaces a base-seed decision, compare the two. Carry forward each constraint of the old decision that the user did not explicitly drop. If it is unclear whether a constraint still holds, file an open thread.
   - Every merged decision keeps the upstream dependency or rationale it rests on, where the base seed or conversation states one. This includes base-seed decisions kept unchanged. For example, "behavior X is unchanged" must still name the earlier change that already handles X. Do not drop the reason when copying or rewording a decision. The grounding pass checks this too.
   - Cross-check every item you are keeping as settled against the session's closing statements, such as a turn saying an item is not needed, is done, or has no remaining criteria. If a closing user turn drops or contradicts a settled item, follow that user turn. If only an assistant recap contradicts it and no user turn settles which holds, file an open thread instead of keeping the item as settled.
   - Update `summary` and `next_action` to reflect the merged state.
   - **Post-merge consistency pass.** After you fold a resolution into the base seed, reconcile each decision it touched as a whole. Do not stop at the decision the thread names. First, for each resolved thread, list in your working notes every decision it affects. Cover threads resolved in this merge and threads the base seed's `disposed_threads` records as `decided` in earlier iterations, because a new resolution can collide with an older one. Search every decision, plus the `deferred` and `out_of_scope` lists, for clauses that this resolution or an earlier one in the same merge widens, narrows, or replaces. One example is an unscoped statement that the resolution now limits to one case. Another is a decision still hardcoded to one target after a resolution made other targets valid. Check each such scope assumption against every target that is now valid. Rewrite or drop each stale clause so the decision does not contradict itself. Then check that each thread lands in exactly one of `decisions`, `deferred`, `out_of_scope`, or `open_threads`. If a thread appears in more than one, for example in both `deferred` and `out_of_scope`, keep the disposition a user turn confirmed and remove the other. If no user turn settles which one holds, file an open thread instead.
   - Derive `status` as defined in step 2.
5. Set `producer: "to-seed"`. Set `source: {"type": "seed", "ref": "<base-seed-path>"}` where `<base-seed-path>` is the path of the original seed from the handoff. **Do NOT write a `base_seed` field** — lineage is expressed entirely through `source`. In Mode 3, keep the file's existing `source`, `slug`, `created`, and thread ids instead. Increment `iteration` by 1 from the file's current value.
6. The merged object is what gets written in step 3. In Mode 2 it is a new seed file, not an in-place overwrite of the base. In Mode 3 it overwrites the named seed (step 4).

**Grounding pass (required before 3a, all modes):**

Before writing the seed temp file, check every claim in the draft. Personas read the draft as evidence, so an ungrounded claim spreads through review.
- Each claim, number, and enumerated list traces to a turn where the user said or accepted it, or to ARGUMENTS. Drop list items that only appeared as examples in a question. This applies to process instructions too, such as a step to follow the repo's test conventions or to run a linter. Include one only when source text states it, and omit it otherwise. Do not add boilerplate instructions. The generic-wording rule below covers how to phrase a step the source states but never names a command for. It does not license adding a step. The test-conventions rule below shapes assertions already recorded. It does not add an instruction to follow conventions.
- A relationship claim, such as a ticket's parent, project, or linked items, needs explicit source text that states the relationship: a user turn, ARGUMENTS, or a source field you read. A relation's title or a linked item's name alone does not ground it. Do not infer a relationship from that. If no source text states it, omit the claim.
- Rationale the user never confirmed, codebase claims, library or framework defaults, claims about how a third-party service or tool behaves (e.g. where a dev environment routes outbound email), and figures carried from chat need a source check. Check a library default against its docs or installed source, and a service or tool claim against its config or docs. This covers caller ARGUMENTS claims and subagent hand-backs too. In Modes 2 and 3 it also covers codebase claims inherited from the base seed. A base seed's claim is not already verified just because an earlier run wrote it. Re-check it against the current repo during the merge. If you cannot check one, keep it marked unverified. Do not state it as a settled decision. Every `decisions[]` entry cites the user turn that confirmed it. An item that an assistant turn or a grill summary called settled, with no user confirmation, stays in `open_threads`. This holds even when a panel refutation would move it to `decisions`. Only a cited user turn that confirms it can move it.
- Carry each hand-back's open checks, caveats, and "not verified" notes forward with their status intact. This includes negative-scope findings, such as a claim that something is absent, out of scope, or has no other callers. Copy each investigator or subagent caveat into the seed word for word. Do not paraphrase, shorten, or merge caveats. If a caveat needs a plain-English gloss or a later source check changed its status, add that beside the verbatim text instead of rewording it.
- Reflect each verified investigator or subagent fact in the open thread or decision it bears on. For each decision, check that every qualifier or limitation the source findings state for it appears in the decision text.
- Route an unverified gap or a spec conflict between sources that changes what gets built to `open_threads` (this makes `status` `draft`). Put other unverified gaps in `risks_and_tradeoffs`, but only gaps the conversation discussed. A gap that no turn discussed, such as behavior the draft leaves unspecified, goes to `open_threads` if it changes what gets built. Otherwise omit it. Two exceptions apply: the user set it aside, or a rule above names `risks_and_tradeoffs` for that kind of gap. Do not file an undiscussed gap as a risk just because it seems minor. If you cannot resolve an item during this check, file it as an open thread. This split does not apply to a draft decision that fails the speaker or turn-order check, for example one whose quoted user turn came before the plan it is credited to, or whose speaker was an assistant or subagent. Move that item to `open_threads`, not `decisions` or `risks_and_tradeoffs`, even if it would not change what gets built. Run the speaker check on every quote in the draft, not only on decisions. Before the review step, find the source turn for each quote in `open_threads`, `risks_and_tradeoffs`, `further_notes`, `summary`, and every other field. Confirm that the speaker the draft names actually said it. If the draft credits the user with words an assistant or subagent wrote, name the real speaker or drop the quote. Do not leave it credited to the user.
- An item the user did not explicitly confirm goes to `open_threads` by default. This includes an assistant proposal to keep, defer, or drop something. The 'Nothing stays undecided' exit rule does not apply to it. Do not route it to `decisions`, `deferred`, or `out_of_scope` until a cited user turn confirms it. One exception: an unconfirmed exclusion still goes to `further_notes`, as the REJECT gate says.
- Carry accepted options over whole: every clause of the chosen option's description, including fallback behavior, not a subset. Do not widen the option either. Before the review step, compare each decision to the wording the user accepted. A decision must not add a target, file, component, or alternative that the accepted wording did not name. For example, if the user accepted a change in one file, do not write "that file and/or a related helper". If a wider scope seems needed, file an open thread instead of widening the decision. Also carry into that decision's text each consequence or tradeoff shown to the user before they chose, such as a side effect or a mismatch the question named. Skip one only if a later user turn dropped it or a source check refuted it. Keep the user's own product definitions verbatim. Keep per-entry source values (titles, names, numbers) verbatim. Do not generalize one entry's value to the others.
- Carry each stated user requirement into the decision it belongs to, including qualitative ones such as a tone or feel.
- **Named-entity completeness check.** Before the review step, list every entity the conversation named in an enumeration, such as the writers, readers, callers, or consumers of a shared file or API, or the components a change touches. Confirm each one appears in the draft, or is explicitly excluded with a reason. When a draft decision names a subset of an enumerated list (e.g. "another writer is X"), check it against the full list the user turn gave. Do not keep only the first or most recent item. If a named entity is missing and you cannot tell whether it was dropped on purpose, add it or route the gap per the rules above. When the draft lists excluded or untouched items, for example in `further_notes`, do not rebuild that list from memory. Before writing it, diff it against every task or item ID mentioned earlier in the conversation, including IDs from an earlier inventory the assistant listed. Account for each missing ID.
- When a spec or ticket is a source, give every requirement it states a disposition: a decision, an open thread, a `deferred` entry, or an `out_of_scope` entry. Do not drop one because the conversation never discussed it.
- **Check risks against the final approved ticket.** When the conversation revised a ticket or spec and the user approved a final version, check each entry in `risks_and_tradeoffs`, and any other item that refers to the ticket's content, against that final version, not an earlier draft. If the approved version dropped the content a risk refers to (e.g. repro steps or a named scenario), remove or reword the reference. If you cannot tell which version is final, mark the reference unverified.
- **Parent-scope carry-over check.** When the draft is a child seed taken from a parent or umbrella seed (e.g. one phase of a larger plan), compare the parent against the draft before the review step. This applies even when the parent was read only as reference (Mode 1). Go through every parent item that bears on this child: scope items, non-goals, gaps marked as not being built, scope boundaries (where this child's work starts and stops, including handoff points to sibling work), success metrics, and presets or config values (e.g. a raised limit or a default setting). Each one must appear in the draft with its parent disposition, or be explicitly excluded with a reason. A not-built gap the parent recorded as a user decision stays an `out_of_scope` entry. Do not silently drop it. If you cannot tell whether a parent item applies to this child, file an open thread instead of dropping it.
- Name deferred items concretely. If the source names the files or items, list them, not just a count.
- Check claims in `solution` and other summary fields against any locked list in the conversation, such as a scope list or test list. They must not go beyond it.
- An announced grill branch that was never walked, or a user thought left cut off or unanswered, becomes an `open_threads` entry, unless the user set it aside.
- Reconcile `decisions` with `out_of_scope`. Drop stale grill phrasing that a later exclusion contradicts. Do not add an `out_of_scope` carve-out or rationale the user never stated.
- **Self-consistency pass (all modes).** When the draft has more than one decision, compare every pair across `decisions` and `implementation_decisions` before the review step. Look for conflicts in units (what one item, file, or change represents), cardinality (e.g. one X per Y in one decision, one X per Z in another), and labels or classifications applied to the same case. Also look for rules that can both apply to the same case but require outcomes that cannot both happen. For each decision that sets a field's value (e.g. a status, type, or category on a record), find every other decision that sets or depends on that same field and check that they agree. A blanket rule such as "every X gets value V" conflicts with any conditional rule that assigns that field a different value in some case. When the grill answer carried a qualifier or parenthetical (e.g. "only when", "unless", "(for manual runs)"), keep it in the decision text. Do not widen it into a blanket rule. Decisions taken from different grill questions are the usual source. For example, "every run does A first" and "an idle run changes nothing" conflict on an idle run where A would change something. For each pair of rules, ask whether both can apply to one case. If they can, name that case in the conflict. If a user turn settles which side holds, rewrite the other decision to match. If no user turn settles it, file an open thread. Do not pick a side yourself. If fixing a conflict leaves a related question undecided, file that question as an open thread too. The pairwise comparison above covers only `decisions` and `implementation_decisions`. It does not check that an exemption holds everywhere. So when the draft states an exemption or carve-out (e.g. a kind of input that a check skips), confirm that every validator or check rule and every evidence range in the draft applies it the same way, in every field. If a rule contradicts the exemption and a user turn settles which side holds, rewrite the rule to match. If no user turn settles it, file an open thread.
- **Evidence-range coverage check.** When the draft splits evidence into bins or ranges (e.g. time windows, line ranges, or turn ranges), check before the review step that adjacent bins meet with no gap and that together they cover the full span the claim rests on. A gap, such as a stretch of time between two windows, can hide evidence. Close each gap by widening a bin or adding one. If a gap is intentional, say so in the draft and give the reason. If you cannot tell whether the bins cover the full span, mark that range unverified.
- Reconcile earlier answers against later ones, in every mode. In a multi-question session, a later user answer can add to, narrow, or replace an earlier one. When it does, update every draft item built from the earlier answer to match. For example, a later answer that names a second touchpoint makes an earlier "only X" claim stale, so widen or drop that claim. Only a later user turn can supersede an earlier answer. An assistant recap cannot. If it is unclear whether the later answer supersedes the earlier one, file an open thread instead of picking one.
- Leave optional sections such as `testing_decisions` empty rather than adding defaults. An ad hoc check run during the session goes in `testing_decisions` only if the user adopted it. Omit implementation details nobody discussed. File one in `open_threads` only if it changes what gets built.
- When `testing_decisions` or a decision prescribes assertions, phrase them to follow the repo's test conventions (nearest CLAUDE.md, neighboring tests). Do not narrow an assertion to one field when the convention checks the whole item. This shapes recorded assertions only. It does not add tests.
- Use generic wording (e.g. "run ruff check and format") for commands, flags, paths, and process steps the conversation never named.

### 3. Verification stage

Run this stage after synthesis populates all seed fields in memory and before anything is written to disk.

**`next_action` option check.** Before 3a, diff the draft's `next_action` against its source offer. The source offer is the base seed's or handoff's `next_action` in Modes 2 and 3, or the last next-step offer in the conversation. List every downstream option the source offered, such as two skills to choose between. Each one must still appear in the draft. `next_action` stays a single string, so name the options together in it (e.g. "run /skill-a or /skill-b"). Drop or narrow an option only when a cited user turn chose among them or ruled one out. If no user turn did, restore the missing options. This rule covers handoff next steps too.

**Pipeline order is strict:** synthesis mints the disposed-id lock list (step 2) before any persona agent spawns. This ensures agents cannot re-raise a disposed thread by any name.

#### 3a. Prepare the cleaned transcript and seed temp file

Before spawning any persona, produce two temp files:

**Cleaned transcript:**

1. Resolve the session JSONL path using `$CLAUDE_CODE_SESSION_ID` and `$CLAUDE_CONFIG_DIR` (or the hook-provided `transcript_path` env var). The filter script handles resolution — see `~/.dotfiles/claude-code-shared/scripts/seed-review/filter-session-transcript.sh --help`. Store the resolved session JSONL path as `RAW_TRANSCRIPT_PATH`.

2. Run:
   ```bash
   bash ~/.dotfiles/claude-code-shared/scripts/seed-review/filter-session-transcript.sh /tmp/cleaned-transcript-${CLAUDE_CODE_SESSION_ID}.jsonl
   ```
   Store the output path as `CLEANED_TRANSCRIPT_PATH`.

3. If the script exits non-zero (JSONL not found or unresolvable), mark the entire verification stage as failed (all 4 personas failed), note the error, and jump to step 3d. Do not spawn any persona agents. Do not author or summarize the transcript as a substitute.

**The orchestrator must never author or summarize the transcript.** Only the deterministic pre-filter script may produce `CLEANED_TRANSCRIPT_PATH`. An LLM-authored transcript reintroduces the mirror problem this stage is designed to prevent.

**Seed temp file:**

Write the draft seed JSON with the Write tool, not a bash heredoc, to:
```
/tmp/seed-${CLAUDE_CODE_SESSION_ID}.json
```
Store the output path as `SEED_PATH`. Validate it before any persona spawns:
```bash
bash ~/.dotfiles/claude-code-shared/scripts/seed-review/validate-seed.sh "${SEED_PATH}"
```
On failure, fix the draft, rewrite `SEED_PATH`, and re-run. Do not pass an invalid seed to the personas. Later patches to the seed JSON follow the same rule. This includes applying upheld refutations and fixing validation failures. Make each patch with the Write tool, or put the patch logic in a script file and run that file. Do not patch with an inline python command or heredoc. Seed text can contain words that a command hook flags, and the hook can then block the inline command. Pass this path to all personas and judges. Do not inline the seed JSON in any agent prompt — passing a file path prevents generation drift when spawning multiple agents simultaneously.

**Timeout policy (applies to every persona/judge spawn in 3b and 3c):** this fan-out has no natural completion signal if a spawn stalls, and it has hung indefinitely in practice. Spawn every persona and judge agent with `run_in_background: true`, then collect each with `TaskOutput` using `timeout: 600000` (10 min) and `block: true`. If `TaskOutput` is unavailable in the session, rely on the background-agent completion notifications instead, with the same 10-min budget and retry rule. If `TaskOutput` does not return a completed result within the timeout, call `TaskStop` on that task_id and treat it exactly like a failed spawn: it gets the same one retry as a parse mismatch (same 10-min budget), and if the retry also times out, record the failure as `<agent name>: timed out after 10m` and fall through to that stage's existing failure handling. Never wait past this budget — a stalled spawn must surface as a recorded failure, not a silent hang.

#### 3b. Spawn all 4 adversary persona agents in parallel

In a single message, spawn all four adversary personas simultaneously. The input shape is inlined here — open `~/.dotfiles/claude-code-shared/contracts/persona-input-contract.md` only if you suspect drift. Each persona prompt carries:
- `seed_path: <SEED_PATH>` — a file path, not inline JSON
- `transcript_path: <CLEANED_TRANSCRIPT_PATH>` — a file path, not inline transcript text
- The disposed-id lock list (hard constraint: do not raise threads with these ids)

Agents to spawn (by registered agent name, not file path; these are the exact `subagent_type` values, no namespace prefix):
- `persona-grounding` — hunts unsupported content and fabricated rationale
- `persona-accuracy` — hunts semantic drift and stale-resolution
- `persona-completeness` — hunts missed branches, premature closure, dropped dependencies, merge-loss
- `persona-coherence` — hunts contradiction, misclassification, dropped human dispositions, relabel-resurrection

Each persona returns a JSON array of refutation objects (`[]` if nothing found). Normal-form object shape (inlined — no need to open the contract): `{persona, field, claim, problem, transcript_span}` where `transcript_span` is a verbatim quote or `null`. State this span rule in every persona prompt, because most persona files do not carry it. `transcript_span` must be one contiguous verbatim span from a single message. Never stitch fragments together with `...` or other ellipses, since a stitched quote will not be found in the evidence pack. If the evidence sits in two places, quote the most decisive span or file a separate refutation for each. Error-form: an array whose objects carry an `error` key — detect these by the presence of `error` and never forward them to the judge stage. On a parse mismatch, non-JSON response, or timeout (see timeout policy above), retry that persona once. If the retry also fails, note the failure (agent name + error) and continue to 3c.

**Adversarial framing:** the panel's job is to disprove, not to improve. Additions and new open_threads the panel surfaces auto-apply. Removals (claiming a decision is wrong and should be removed) require a cited transcript span as evidence — no span, no removal.

#### 3c. Short-circuit or adjudicate (batched)

**If all four personas return empty arrays (`[]`):** skip the judge stage entirely. There are no refutations to adjudicate. Proceed directly to step 3d with `refutations_upheld: 0`, `refutations_screened: 0`, and `refutations_reescalated: 0`.

**Otherwise:** the judge stage is batched — at most `1 + 3` Sonnet spawns total, regardless of how many refutations there are. Judges read a small windowed evidence pack, not the full transcript.

**Prep — mint ids and build the evidence pack (do this once):**

1. Merge all normal-form refutations from the four personas into one list. Assign each a stable `ref_id` (`r0`, `r1`, …) in list order. Drop error-form objects (the `error`-key ones) — they never reach the judge.
2. Write the merged list (each object including its `ref_id`) with the Write tool, not a bash heredoc, to `/tmp/refutations-${CLAUDE_CODE_SESSION_ID}.json`. Store as `REFUTATIONS_PATH`.
3. Build the windowed evidence pack:
   ```bash
   bash ~/.dotfiles/claude-code-shared/scripts/seed-review/window-transcript-spans.sh \
     "${CLEANED_TRANSCRIPT_PATH}" "${REFUTATIONS_PATH}" \
     "/tmp/evidence-pack-${CLAUDE_CODE_SESSION_ID}.txt"
   ```
   Store the output path as `EVIDENCE_PACK_PATH`. If the script exits non-zero, treat it as a stage failure: record the error, skip the judge stage, and go to 3d on the degraded path.

   **Span coverage check:** parse M from the script's `OK: <N> refutations, <M> spans located, ...` line. Let S be the count of refutations with a non-null `transcript_span`. Absence claims (null span) never count as misses. A span quoted from calling-skill ARGUMENTS may not appear in the cleaned transcript, so a miss there is expected. Tell the screener the span came from ARGUMENTS and have it check the ARGUMENTS text in the raw transcript. If M is 0 and S > 0, the pack is suspect, likely a cleaned-transcript scope issue. In that case, tell the screener in its prompt that the pack located 0 spans, and also pass `raw_transcript_path: <RAW_TRANSCRIPT_PATH>`. The screener must grep that file, including assistant messages, before it rejects any refutation on `SPAN NOT FOUND` alone. If 0 < M < S, print a one-line warning to the user naming the ref_ids whose pack section reads `SPAN NOT FOUND`. Then continue to the screener. Pass `raw_transcript_path: <RAW_TRANSCRIPT_PATH>` for those ref_ids, and the same grep rule applies to them. This is a warning, not a stop.

**Round 1 — screener (1 Sonnet judge over the whole batch):** spawn one `persona-judge` instance (Sonnet). Its prompt carries: the full `REFUTATIONS_PATH` array (inline the JSON or pass the path and have it Read — passing inline is fine since it is small), `evidence_pack_path: <EVIDENCE_PACK_PATH>`, `transcript_path: <CLEANED_TRANSCRIPT_PATH>` (escape hatch — the judge defaults to the pack and only greps the full transcript when far-context settles a verdict), and `seed_path: <SEED_PATH>`. It returns a verdict array — one `{ref_id, verdict, reason}` per refutation. Validate against the inlined verdict shape below (open `~/.dotfiles/claude-code-shared/contracts/verdict-contract.md` only on suspected drift). On a parse mismatch, non-JSON response, or timeout (see timeout policy above), retry that judge once.

- For each `ref_id` the screener marks `rejected`: increment `refutations_screened`. It is terminated and does not escalate, unless the tool_result rule below applies.
- **Tool_result re-escalation (narrow):** the orchestrator never flips a screener verdict itself. A `rejected` ref_id may go to round 2 only when all of these hold:
  - The screener's `reason` says the evidence was ambiguous, missing, or `SPAN NOT FOUND`. A reason that rules on judgment does not qualify, such as "problem does not follow" or "out of context".
  - A `tool_result` in the transcript resolves that gap. Example: the orchestrator's own bash output lists the PRs in an unambiguous order.
  - You can quote that `tool_result` text verbatim. A fixed-string grep of the cleaned or raw transcript finds the quote.
  When all hold, add the ref_id to the escalation set. Count it in `refutations_reescalated`, not `refutations_screened`. Give the panel the verbatim quote and say which transcript file holds it. If that file is the raw transcript, also pass `raw_transcript_path: <RAW_TRANSCRIPT_PATH>`. Add no argument of your own. The panel must grep the quote before relying on it. Each ref_id may be re-escalated at most once. If in doubt, leave the rejection standing.
- The set of `ref_id`s marked `upheld`, plus any re-escalated under the rule above, is the **escalation set**.
- **Screener fails after retry:** record the failure (degraded-path accounting as in 3b) and go to 3d on the degraded path — do not run round 2 on an unscreened batch.

**Round 2 — panel (3 Sonnet judges over the escalation set):** if the escalation set is empty, skip round 2. Otherwise spawn 3 fresh `persona-judge` instances simultaneously (Sonnet), each receiving only the **escalation set** of refutations (with their `ref_id`s and any re-escalation quote), the same `EVIDENCE_PACK_PATH`, `transcript_path: <CLEANED_TRANSCRIPT_PATH>` (same escape hatch), and `seed_path`. The round-1 verdicts are not reused as a pre-vote — all 3 panelists judge the subset fresh. Each returns a verdict array. Retry any panelist once on a parse mismatch or timeout (see timeout policy above).

Apply a flat 2-of-3 majority **per `ref_id`**: a refutation is upheld only if ≥2 non-failed panelists return `upheld` for that id. Apply every upheld refutation to the draft seed in memory (see adversarial framing above). If applying one surfaces a new consequence the user never decided, add it to `open_threads`, not `decisions`. Decisions come only from what the user stated or accepted. Refutations that fall to a `rejected` majority are dropped.

**Verdict shape (inlined):** the judge response is a JSON array; each element is `{ref_id, verdict, reason}` with `verdict` ∈ `{upheld, rejected}`, or an error-form array `[{error, details?}]` on failure.

**Verdict coverage (screener and each panelist):** after the shape check, confirm the judge's verdict `ref_id` set equals its input `ref_id` set. If ids are missing, re-prompt that judge once for the missing ids only. This shares the judge's single retry, so a judge already retried for a parse mismatch or timeout gets no second re-prompt. Ids still missing count as a failure of that judge for those ids. For the screener, apply the screener-failure rule. For a panelist, count it as failed for those ids in the 2-of-3 tally.

**Failure handling (round-2 panel):** if 2 or more of the 3 panelists fail (error-form, unparseable, or timed out after retry), the panel is unusable — record the failure, leave the escalation set's refutations unapplied, and take the degraded path at 3d.

#### 3d. Build the verification stamp and clean up

After all refutations are adjudicated:

1. Delete the verification temp files. Some may not exist if the judge stage was skipped. The script skips missing paths and unset vars. Do not run `rm` over these variables. If this run created any other temp file beyond these four, add its path to the same script call. Never remove it with a raw `rm -f` or `rm -rf`. The script only deletes regular files under a temp root. If it refuses a path, leave that path in place and tell the user. Do not fall back to `rm`.
   ```bash
   bash ~/.dotfiles/claude-code-shared/scripts/seed-review/cleanup-verification-temp.sh "${CLEANED_TRANSCRIPT_PATH}" "${SEED_PATH}" "${REFUTATIONS_PATH}" "${EVIDENCE_PACK_PATH}"
   ```

2. Write the `verification` field onto the draft seed:

```json
{
  "iteration": <current iteration integer>,
  "personas": ["grounding", "accuracy", "completeness", "coherence"],
  "refutations_upheld": <count of upheld refutations>,
  "refutations_screened": <count of refutations the round-1 screener marked rejected (never escalated)>,
  "refutations_reescalated": <count of screener-rejected refutations sent to round 2 under the tool_result rule>,
  "clean": <true if refutations_upheld === 0>,
  "status": "verified"
}
```

**Degraded path:** if any persona or judge failure was recorded in 3b/3c and was not recovered, set `verification.status` to `"degraded"` instead of `"verified"`. Do not silently write a degraded seed. Present the user with:

```
Verification incomplete — the following agents failed to complete:
  <list of failed agent names and errors>

Options:
1. Rerun only the agents that failed
2. Save as-is — write the seed with verification.status: 'degraded'
   (note: to-tasks will surface this with an override prompt — you will not be hard-blocked)
```

Abort is never an option. The seed is always written. If the user picks option 2, write `verification.status: "degraded"` and continue to step 4.

### 4. Write the seed file

In Mode 3, skip steps 1–3 below and write back to the named seed path. No new timestamped file.

1. Derive a slug from the title (lowercase, kebab-case, max ~40 chars).
2. Run `~/.dotfiles/claude-code-shared/scripts/scaffolding/doc-filename.sh <slug> json` to get the filename (`YYYYMMDD-HHMM-<slug>.json`).
3. Resolve the output path: `docs/seeds/<filename>` under the git toplevel (`git rev-parse --show-toplevel`), not cwd. Outside a git repo, use cwd. Create `docs/seeds/` if it does not exist.
4. Write the JSON file with the Write tool. Include all required fields including `schema_version: "4"`, `producer`, `source`, `status`, and `verification`. Never auto-commit.
5. Validate the written seed: `bash ~/.dotfiles/claude-code-shared/scripts/seed-review/validate-seed.sh <seed-path>`. On failure, fix the draft, rewrite the same path, and re-run. Do not stop with an invalid seed on disk.

### 5. Pipeline gate

After writing, check `status`:

**If `status` is `"draft"` (open_threads non-empty):**

Print the open threads and suggest how to continue. Do not use `AskUserQuestion`. Output text like:

```
Seed written to docs/seeds/<filename> (status: draft)
Open threads (<N>):
  - <thread text>
  ...

To resolve:
  /grill-me docs/seeds/<filename> — drill these threads in this window
  /grill-with-docs docs/seeds/<filename> — drill against the existing domain model
  Say "write a handoff" to park this for a fresh window.
```

Then stop. If the user responds "write a handoff" (or similar), write the handoff doc:
  1. Generate a handoff doc (same logic as `/handoff`). Save it under `docs/handoffs/` using `~/.dotfiles/claude-code-shared/scripts/scaffolding/doc-filename.sh <slug> md`.
  2. Frame the open threads as the explicit agenda for the next session.
  3. Name `grill-me` and `grill-with-docs` in the handoff's "suggested skills" section.
  4. Embed a machine-readable seed-context block so the Mode 2 return trip can find the base seed:

     ````
     ## Seed Context
     ```json
     {
       "base_seed": "docs/seeds/<filename>",
       "open_threads": [
         {"id": "<id>", "text": "<thread text>", "first_seen_iteration": <n>}
       ],
       "disposed_threads": [
         {"id": "<id>", "text": "<thread text>", "disposition": "<decided|deferred|rejected>", "iteration": <n>}
       ]
     }
     ```
     ````
  5. Output the handoff path and stop. Do not invoke any downstream skill.

**If `status` is `"ready"` (open_threads empty):**

Run `python3 ~/.dotfiles/claude-code-shared/scripts/shared/print-skill-next-steps.py to-seed` and print the output as the closing suggestion. Do not use `AskUserQuestion`. Output text like:

```
Seed written to docs/seeds/<filename> (status: ready)

What's next:
<skill-next-steps.py output>
```

Then stop.

**CRITICAL:** Never commit any artifact. Never push. The only things written to disk are the seed file (every run) and, when status is draft, the handoff doc.

<!-- learning-capture:start -->
Read and execute `~/.dotfiles/claude-code-shared/resources/learning-capture.md`.
This skill's slug is `to-seed`.
<!-- skill-done: to-seed -->
  - `/to-tasks` — ready to implement without a formal PRD
  - `/to-spec` — want a richer PRD before tasking
  - `/prototype` — exploring the idea first
<!-- learning-capture:end -->
