# CONTEXT — claude-code-shared

This repo is the shared Claude Code tooling layer: skills, agents, contracts, hooks,
resources, and scripts consumed by both the `.cch` (personal) and `.cco` (work) Claude
Code profiles. It is infra, not a product codebase — there is no runtime app here, only
markdown-defined behaviors, JSON registries/contracts, and small executable scripts that
enforce or automate them.

## Noun glossary

- **Skill** — a directory under `skills/<name>/` containing a `SKILL.md` (frontmatter +
  instructions) that Claude loads on trigger match. May include `scripts/`, `resources/`,
  `assets/`, or `runs/` subdirectories per `resources/skill-directory-conventions.md`.
  Registered in `resources/model-tiers.json` under `skills`.
- **Agent** — a subagent defined by a `.md` file under `agents/<group>/<name>.md` (frontmatter:
  name, description, tools, model) that a skill spawns via the Agent tool for a bounded,
  stateless piece of work (e.g. `context-loader`, `lint-runner`, `browser-checker`).
  Every agent must be listed in `agents/registry.json`, which is the **source of truth**
  for what agents exist, their model, and their consumer skills.
- **Contract** — a paired `.md` (human-readable spec) + `.json` schema file under
  `contracts/` that defines the exact shape of data passed between a skill and an agent,
  or between pipeline stages (e.g. `seed-contract.md`/`seed-schema.json`,
  `task-contract.md`/`task-schema.json`, `runner-result-contract.md`/`-schema.json`).
  Agents and skills must produce/consume data matching these shapes exactly — contracts
  are the interface boundary, not documentation of intent.
- **Hook** — a shell/python script under `hooks/` wired into a Claude Code profile's
  `settings.json` (`PreToolUse`, `Stop`, etc.) that runs automatically around tool calls
  (e.g. `block-destructive-git.sh`, `tier-advisor.sh`, `stop-hook.py`). Hooks are the only
  mechanism for enforcing "always/never" behaviors — they run in the harness, not as
  model-followed instructions, so they can't be talked out of firing.
- **Resource** — a reference file under `resources/` (or a skill-local `resources/`)
  that a skill or agent reads for extra structured context: format guides, runbooks,
  or config-shaped JSON (`model-tiers.json`, `task-routing.json`, `repo-policy.json`).
  Not user-facing docs — these are inputs to skill/agent logic.
- **Registry** — `agents/registry.json`. The authoritative list of every agent: name,
  file path, model, description, and consumer skills. Anything spawning an agent not
  listed here is spawning an unregistered agent; `register-skill` exists to keep this
  file (and `model-tiers.json`) in sync when a new skill or agent is added.
- **Pipeline stage** — one node in the workflow DAG defined by `skill-pipeline.json`
  (`skills[<slug>].next: [{skill, when}]`). Encodes which skill logically follows
  another (e.g. `to-seed` → `to-tasks` → `dispatch-tasks`) so `inject-learning-tail.py`
  can bake an accurate "next step" suggestion into each skill's closing output.
- **Tier** — a model+effort pairing (T1–T4) defined in `resources/model-tiers.json`,
  keyed by skill name (`skills` map) or agent name (`agents` map). T1 = haiku/low
  (lookup), T2 = sonnet/medium (mechanical), T3 = sonnet/high (session default,
  context-aware build), T4 = opus/xhigh (deep reasoning). `scripts/registration/sync-model-tiers.py`
  is the only thing that should propagate tier changes into skill/agent frontmatter.

## Self-improvement loop glossary

- **Seed bank**: the holding area for grilled, approved seeds waiting for the dispatcher
  to pick them up. It holds work to do, and nothing else.
  _Avoid_: bank (alone), which reads as the whole loop.
- **Change record**: a committed log entry for one change merged to main. It says what
  changed, when, and how it got there. It describes finished work, so it is not a seed
  and never lives in the **Seed bank**.
- **Attribution spine**: the records and detectors that tie a regression back to the
  change that caused it. **Change records** are part of it.
- **Lane**: the route a change took into main: `manual`, `seed` or `learnings`. Every
  **Change record** names one.
  _Avoid_: lane for agent folders. Those are groups.
- **Write-back**: the post-merge step that copies merged-PR outcomes onto learnings
  (`lane_writeback.py`), then appends the metrics line and pushes the learnings files. It
  runs from the `post-merge` git hook on main, once per pull, and starts no model.
  Learnings are applied by hand with `/improve-skill-learnings`; no scheduled job does it.
  _Avoid_: kick or tick for it. Those named the removed background pass.
- **Benchmark reminder**: the post-merge digest line and the session-start line that name
  merged learning PRs into a skill that has no benchmark score yet. It reminds; it never
  scores by itself.
- **Blocked**: a legacy label on old lane PRs that failed the removed gate. No code opens or
  reads such PRs now.
  _Avoid_: blocked for `needs-human-review`, which means the change needs the user's judgment.

## Skill benchmark glossary

- **Benchmark score**: an estimate of how often a skill returns output the user accepts
  with no corrections, across the test cases in its eval. Each **Correction kind** that
  applies to the skill carries equal weight. Kinds that cannot fail for that skill drop out.
  It is an absolute score. Two runs are compared on the test cases they share, so a growing
  eval never breaks the trend. It scores the skill as written: the simulator sees only
  SKILL.md, never the benchmark's own fix notes.
  _Avoid_: quality score, rule score. The score no longer means "follows its own SKILL.md".
- **Accepted output**: output the user would take as is, with zero corrections. Every
  assertion exists to predict this. An assertion whose failure would not draw a correction
  does not belong in the eval. Each assertion is pass/fail: would this draw a correction,
  yes or no. Precision comes from many assertions across many test cases, not from graded
  anchors.
- **Correction**: one time the user pushed back on a skill's output. Each one is captured
  as a learning, so the learnings file is the record of real corrections.
- **Correction kind**: what was wrong with an output the user corrected, such as fabricated
  rationale or a dropped decision. Kinds are derived from real corrections, seeded from the
  to-seed persona hunt lists. Draft set: grounding, accuracy, completeness, coherence,
  scope, clarity, validity. A kind applies to a skill once that skill has at least 3 real
  corrections of that kind. Validity applies whenever the skill produces a contract format.
  _Avoid_: cause. A learning's `cause` field says where in the pipeline a mistake started,
  not what was wrong with the output.
- **Eval-eligible skill**: a skill with 10 or more usable **Corrections** (not `invalid`).
  Only these get an eval. Tool-heavy skills are covered through **Next-turn test cases** at
  decision points. Execution failures, such as a script crashing, are out of scope. Agents
  are out of scope; `/improve-agent-benchmarks` has its own bench. Eligibility is one-way:
  a skill that reached 10 stays eligible. An eval for a skill that never reached 10 is
  retired, and the skill gets a fresh eval when it crosses the line.
- **Test case**: one **Test case input** plus its **Test case assertions**. It is the unit
  that is added, held out or retired. It records the id of the learning it came from.
  _Avoid_: scenario, the old name (still the `scenarios` key in eval.json). In tdd's
  benchmark, say "benchmark test case" when tdd's own unit tests are also in play.
- **Test case input**: what the skill is run on for one **Test case**. Built from a real
  **Correction**: a trimmed real excerpt only when the source session was about dotfiles
  itself, otherwise a generic rewrite with no client names, paths, code or ticket ids.
  Everything a benchmark needs is safe to commit, so any machine can run it.
- **Next-turn test case**: a **Test case** for a conversational skill. Its input is the
  conversation up to just before a real mistake. The skill produces only its next message.
- **Test case output**: what the skill produced for one **Test case input** in one run.
  Judges and scripted checks rule on it.
- **Test case assertion**: a pass/fail check that runs only on its own **Test case**,
  because it checks something only that input contains.
- **General assertion**: a pass/fail check that runs on every **Test case** in its eval.
  The user reviews each one when an eval is rebuilt: wording, **Correction kind**, and the
  real corrections behind it. Every assertion, of either scope, names its kind and at least
  one real correction, or it is cut.
- **Consistency template**: one of the three starting drafts for a **General assertion**
  under the coherence **Correction kind**: number_consistency, no_contradictions and
  plan_cohesion. Each is pass/fail. At each rebuild one is kept only when real corrections
  of that skill back it, and it goes through the same review as any other general
  assertion. Nothing adds them to every eval, and a scripted check may replace the judge.
  _Avoid_: built-in assertion, the old name for the always-included, 5-anchor version.
- **Regression case**: a **Test case** built from one real **Correction**, so the same
  mistake fails the benchmark if it comes back. It is admitted only after it fails on the
  skill before the fix and passes after. One that passes both times guards nothing and is
  redrafted. A group is verifiable through any member (a fix commit, or a recorded
  `dotfiles_sha` or `dotfiles_base_sha` commit still in the repo); the case is built from
  the newest such member.
- **Open case**: a **Test case** for a **Correction** with no fix yet (status captured or
  stale) and a recorded state: `dotfiles_sha`, or `dotfiles_base_sha` (the commit shared
  with main) when the `dotfiles_sha` commit is gone after a rebase merge and cleanup. The
  case fails at that recorded state and still fails at HEAD. Gate verdict `open`: a known failure the skill has not fixed. It differs
  from a **Regression case**, which must fail before a fix and pass after. An open case is
  kept out of the regression count and becomes a **Regression case** once a fix lands and
  it passes after.
- **Retired test case**: a **Test case** or **General assertion** left out of later scores
  but kept with its history. Test cases are only added or retired, never edited. A fixed
  test case is a new test case.
- **Score set**: the small, capped part of an eval used for the trend: up to 5 test cases
  per applicable **Correction kind**, confirmed learnings first, newest first. Runs on every
  learning apply.
- **Mistake group**: learnings that record the same mistake with the same trigger, grouped
  by a model and checked by a separate checker. It lists every member id. A new capture
  that matches a group joins it instead of adding a **Test case**.
- **Regression suite**: one **Test case** per **Mistake group**, run in the background
  to catch a known mistake coming back. A skill is queued when its files or its models
  change. It runs after 24 hours without changes, or after 3 days queued, at most once a
  day. A failure is traced to the commit that caused it by re-running only the failing
  test cases.
- **Skill regression watcher** (`skill-regression-watcher`): the launchd job that runs
  queued **Regression suites** on any of the user's machines. It checks every 30 minutes.
  When a suite is due, the 5-minute load average is under half the CPU cores, and the
  battery is at 30% or more or charging, it asks the user before running. The prompt shows
  the measured token cost estimate. The user can run now, skip this time, or deny for the
  rest of the day. It runs on the user's subscription. It keeps the machine awake while a
  run is going. It follows the review-watcher pattern: a banner with buttons only, a cmux
  status pill, and a "Regression Queue" pane where numbered picks choose single skills.
  _Avoid_: background runner. Several launchd watchers exist, such as `pr-revise-watcher`.
- **Compaction**: merging redundant test cases in a **Regression suite**. It is proposed
  automatically when a suite's median run time over its last 3 runs passes 30 minutes, or
  it holds more than 100 test cases. A merged test case must fail wherever each original
  failed. Originals are retired, never deleted. Test cases that never fail are kept: that
  is the guard working.
  _Avoid_: pruning, which implies dropping passing test cases.
- **Held-out set**: about 40% of an eval's test cases, picked at random within each
  **Correction kind**, used only for scoring. The model that rewrites a skill, and the
  simulator, never see these test cases or their results. A test case's side is fixed when
  it is added. The rest is the **Tuning set**.
- **Judge**: a model that rules pass/fail on one assertion. It sees the **Test case input**
  and **Test case output**, never the SKILL.md. Three judges vote per assertion; 2 of 3
  decides.
- **Calibration set**: real outputs with a known verdict, used to test the judges. Known-bad
  outputs come from real **Corrections**, and known-good outputs from runs the user accepted.
  A judge setup that passes a known-bad or fails a known-good is not trusted until fixed.
  The user also spot-checks a sample of judge verdicts each time an eval is rebuilt.
  Outputs follow the same commit-safe rule as **Test case input**.
  _Avoid_: gold set, which suggests hand-written ideal answers.
- **Validity check**: a scripted `check` assertion that proves the next step can use the
  output, such as a seed matching `contracts/seed-schema.json`. Scored by code, never by a
  judge.

## Browser verification glossary

- **Baseline** — the "before" render of a route, captured by replaying the same
  check against the feature branch's merge-base with the base branch (default) or, as fallback, against the working tree
  before the change is built. A new route has no Baseline.
  _Avoid_: golden, snapshot (unless meaning committed Playwright golden files).
- **Candidate** — the "after" render of the same route and steps, captured on the
  feature branch.
- **Visual diff** — the pixel-level delta between Baseline and Candidate. A signal
  fed to the judge, never a pass/fail gate on its own.
- **Visual verdict** — a vision-model judgment of whether the Baseline→Candidate
  change matches the intended change and nothing else regressed. One of `expected`,
  `regression` (blocks), `unexpected`, or `uncertain` (both flag `needs_eyes`).
  Decided by a single screener judge; any non-`expected` screener result goes to a
  3-judge panel, 2-of-3 majority, no majority means `uncertain`. Judges the delta
  only, never aesthetics: flaws already present in the Baseline are not findings.
  Mobile-viewport `regression` is advisory (downgraded to `needs_eyes`); only desktop
  `regression` blocks.
  _Avoid_: as_intended, pass (for visual outcomes).
- **Check Spec** — the declarative, repeatable definition of one browser check: Role,
  viewports, and ordered steps (navigate, interact, capture, expect). Executed
  identically against Baseline and Candidate by a deterministic runner. Ephemeral:
  lives in excluded scaffolding, never committed to the target repo.
  _Avoid_: assertions (as the whole check), check script.
- **Planned check** — a Check Spec authored at planning time from seed intent.
- **Derived check** — a Check Spec inferred (Opus tier) from an FE-touching or
  response-shape-changing diff when no Planned check exists. Intent is unknown, so any
  visible change resolves to `needs_eyes`, not `expected`.
- **Unchecked consumer** — a route rendering a changed shared component beyond the
  derivation cap; listed in the Verification Report, not checked.
- **Exploratory pass** — a bounded, live-browser agent session run only to diagnose a
  failed step or uncertain Visual verdict. Produces explanation, never a verdict.
- **Verification Report** — one private artifact per build run showing Baseline,
  Candidate, and Visual diff per capture with verdicts. Fills live during the run;
  the reviewer can dismiss or reject (with a note) each capture. Never blocks the run.
  Rejects are harvested by `pr-revise` as a feedback source alongside PR comments.
- **needs_eyes** — task state for a check whose Visual verdict is `unexpected` or
  `uncertain`. Awaits async review in the Verification Report; does not block.
- **Publication** — automatic end-of-run export of every kept Baseline/Candidate pair
  plus a paste-ready `## Visual changes` snippet to `docs/visual-changes/<branch-slug>/`
  for manual attachment to the PR. Never pushed; deleted once the PR merges.
- **Base server** — one fresh app instance serving the merge-base SHA, shared by every
  check in a build run and discarded at run end. Source of all Baselines for that run.
  Runs locally or in a fresh Amp orb, per the repo's verify host.
- **Verify host** — where the app stack and browser run for checks: `local` or
  `amp-orb`. Set per repo in `repo-policy.json`. Planning, judging, and the report
  always stay local.
- **Final sweep** — re-running every Check Spec from a build run against the final
  branch head, to catch cross-task regressions per-task checks miss.
- **Auth Profile** — per-repo declaration of how to obtain an authenticated browser
  state for each Role. Strategy order: project-owned auth setup, then API login, then
  scripted form login, then human-seeded session. Holds no secrets; creds stay with
  the project (`.env.local`) or Keychain. Lives in dotfiles (`repo-policy.json`), never
  in the target repo.
- **Role** — a named identity an Auth Profile can produce state for (e.g. `admin`,
  `firm`, `trial`). Each Role has its own storage state.
- **Freshness probe** — a pre-run check that a Role's stored state still reaches a
  protected page. Stale triggers regeneration; unrecoverable yields `skipped:
  auth_expired`, never a failure.
- **Seed hook** — pre-check calls an Auth Profile declares so Baseline and Candidate
  render against identical data.

## Load-bearing invariants

1. **Absolute-path script references.** Skills and agents must invoke shared scripts
   via the absolute path `~/.dotfiles/claude-code-shared/scripts/<name>` (or the fully
   resolved `/Users/<user>/.dotfiles/...` form), never a relative path or a guessed
   alternate location (`~/.cch/`, `~/.cco/`, `~/.claude/`). If a referenced script is
   missing at that path, stop and surface it — don't silently fall back elsewhere.
2. **`agents/registry.json` is the source of truth for agents.** Every agent that can be
   spawned must have an entry here (name, file, model, description, consumers). Tooling
   (tier-advisor, weekly usage report, sync-model-tiers) reads this file, not the agent
   `.md` frontmatter, to know an agent exists.
3. **`resources/model-tiers.json` keys skills and agents by name.** Both the `skills`
   map and `agents` map must stay in sync with what's actually registered/present on
   disk, or tier-advisor and the usage report will silently miss items. Apply changes
   via `scripts/registration/sync-model-tiers.py --apply`, not by hand-editing frontmatter alone.
4. **`.cch` and `.cco` are symlink farms into this repo, not independent copies.**
   `~/.cch/skills` and `~/.cco/skills` symlink to `~/.claude-code-shared/skills` (itself
   pointing at `claude-code-shared/` in this dotfiles repo), and likewise for `agents/`
   and `settings.json`. There is exactly one copy of every skill/agent/setting; editing
   under `.cch/` or `.cco/` directly edits this repo through the symlink.
5. **Hooks are wired via `settings.json`, not auto-discovered.** A script dropped into
   `hooks/` does nothing until it's registered under the matching `PreToolUse`/`Stop`
   array in `settings.json` (see `block-destructive-git.sh`, `tier-advisor.sh`, etc. in
   the current wiring). Adding a hook file without wiring it is a no-op.
6. **Contracts gate agent I/O.** A skill spawning an agent must shape its prompt to
   match the agent's expected input, and treat the agent's response as matching the
   contract's output schema — validate against `contracts/<name>-schema.json` when in
   doubt, not against what the agent happened to return.

## Context Sources

- `agents/registry.json` — canonical agent list
- `resources/model-tiers.json` — tier assignments for skills and agents
- `skill-pipeline.json` — pipeline stage DAG
- `resources/skill-directory-conventions.md` — skill subdirectory layout rules
- `resources/repo-policy.json` — per-repo branching/domain policy consumed by branching flows
