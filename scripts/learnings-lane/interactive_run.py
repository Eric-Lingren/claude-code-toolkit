#!/usr/bin/env python3
"""interactive_run.py: the pipeline for the interactive /improve-skill-learnings skill.

What: split each learning into requirements (requirement_split), validate each one (validator_prompt.md), draft every
  requirement the validator kept (drafter_prompt.md), through the ported core in validator_stage. Then it stops so the
  user can look at the diff. A learning with only some requirements drafted is still proposed; the user reviews every
  diff before approving.
  propose  nothing is written: no learning row, no target file, no commit. Writes a proposal file holding the would-be
           file contents, the verdicts and the row updates that approval would make.
  show     prints the requirements proposed, the non-applied verdicts, a unified diff per file and, for a skill with a real
           eval.json (eval_case.eligible), the proposed test case. Read-only.
  apply    run only after the user approves. Refuses if a target file (or the eval.json) changed since propose. Writes the
           files, plus the approved test case into the skill's eval.json (atomic replace; "apply <proposal.json>
           no-test-case" leaves the eval.json byte-identical), makes
           one commit (a single Learning-Ids trailer), then updates the learning rows (requirements, applied, stale,
           invalid, retarget, needs-human-review) through update-learning.py. An applied row also gets applied_quote:
           a short verbatim quote of the text added (pick_quote), so write-back can check it at the merged sha.
           It also gets applied_at, the ISO 8601 UTC time of the apply; stamped on applied rows only.
    Test case: a skill with an eval.json also gets a drafted scenario plus assertions (prefer scripted `check` ones), shown
  with the diff and approved with it. It is validated with eval_checks before it is shown; a draft that fails is dropped
  and the proposal says so. Skills with no eval.json (and the 3 stubs) get no test case.
  Background benchmark: when the apply commits to a scorable skill (eval_case.eligible), the commit is queued in the lane
  state dir's benchmark-pending.json (record_benchmark): the first apply of a session sets base (its parent), each later
  one moves head. No model run starts at apply time. `interactive_run.py benchmark`, run once at the end of the session,
  starts `lane_benchmark.py commit <skill> <head> --base <base>` detached, once per pending skill. That scores base and
  head against the post-apply eval.json and stores the result under head in benchmarks.json. A skill that is not
  scorable, or an apply with no commit, queues nothing. A failed queue or start is reported on stderr and never fails the apply.
  A declined proposal is simply never applied: the learning rows and the eval.json stay as they were.
Model calls go through validator_stage (CLAUDE_BIN -p, read-only tools); tests inject the callables.
CLI (positional words only, no flags):
  interactive_run.py propose <target> <ids|all> <proposal.json>
  interactive_run.py show <proposal.json>
  interactive_run.py apply <proposal.json> [no-test-case]
  interactive_run.py pick <target> <triage.json>
  interactive_run.py benchmark [<target>]   start the session's one background benchmark per pending skill
Triage (auto, when a target is picked; there is no triage subcommand): "pick" runs the validator only (no split, no
  drafting) over the target's captured backlog and prints one summary and a y/n. Rows with triaged_at inside the last
  TRIAGE_DAYS (30) days are skipped. "apply <triage.json>" is the y: it writes the verdict statuses (stale, invalid,
  retarget, needs-human-review) and stamps triaged_at on every row triaged. An n runs nothing: every row stays captured.
  Owner pass: the same triage also runs null_target_retry's owner pass over the untargeted rows (improves null) that are
  due: candidates are the 5 gate-class skills (a candidate in skills_run first), the absence anchor is script-grounded
  and an independent judge rules. It is bounded: at most NULL_TARGET_RETRY_MAX_ROWS rows per pick, run in parallel
  (validator_stage.pmap), and a row that stayed unowned is remembered (null-target-retried.json) and not retried until its
  candidates change. The summary shows it, in the same one y/n. Nothing is applied: a row with an owner,
  anchor and judge all passing gets improves set and is promoted candidate to confirmed on y (status stays captured); every
  other untargeted row stays candidate and unowned. triaged_at is stamped on every row the pass tried.
Env: INTERACTIVE_LEARNINGS overrides the learnings file path (tests).
"""
import contextlib
import datetime
import difflib
import fcntl
import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", HERE / "config.py")
validator_stage = load_module("validator_stage", HERE / "validator_stage.py")
null_target_retry = load_module("null_target_retry", HERE / "null_target_retry.py")
requirement_split = load_module("requirement_split", HERE / "requirement_split.py")
eval_case = load_module("eval_case", HERE / "eval_case.py")

UPDATE_LEARNING = HERE.parent / "learning" / "update-learning.py"
QUOTE_MAX = 120  # characters kept of the applied-text quote (the learning row allows 200)
TRIAGE_DAYS = 30  # a row triaged more recently than this is skipped
STATUS_FOR_VERDICT = {"stale": "stale", "invalid": "invalid", "needs-human-review": "needs-human-review"}


def learnings_path():
    return os.environ.get("INTERACTIVE_LEARNINGS") or str(validator_stage.DEFAULT_LEARNINGS)


def now_iso():
    """Current UTC time as ISO 8601 with a Z suffix, the shape learning-schema.json requires for applied_at."""
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(stamp):
    """datetime for an ISO 8601 UTC stamp, or None when it is absent or unparseable."""
    try:
        return datetime.datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def make_updater(learnings):
    """update(learning_id, requirements=None, source=None, status=None, improves=None, improves_type=None,
    applied_quote=None, applied_at=None, triaged_at=None, confidence=None) through update-learning.py against the learnings file's directory. The only writer of
    learning rows."""
    env = dict(os.environ, LOG_LEARNING_DEST=str(Path(learnings).parent))

    def update(learning_id, requirements=None, source=None, status=None, improves=None, improves_type=None,
               applied_quote=None, applied_at=None, triaged_at=None, confidence=None):
        args = [sys.executable, str(UPDATE_LEARNING), "--id", learning_id]
        if requirements is not None:
            args += ["--requirements", json.dumps(requirements), "--requirements-source", source]
        if status:
            args += ["--status", status]
        if improves:
            args += ["--improves", improves]
        if improves_type:
            args += ["--improves-type", improves_type]
        if applied_quote:
            args += [f"--applied-quote={applied_quote}"]
        if applied_at:
            args += [f"--applied-at={applied_at}"]
        if triaged_at:
            args += [f"--triaged-at={triaged_at}"]
        if confidence:
            args += ["--confidence", confidence]
        proc = subprocess.run(args, capture_output=True, text=True, env=env, check=False)
        if proc.returncode:
            raise RuntimeError(f"update-learning failed for {learning_id}: {(proc.stderr or proc.stdout).strip()[-300:]}")
    return update


def role_agent(prompt_file, model):
    """Agent callable for a prompt file next to the lane scripts; the request JSON goes on stdin."""
    return validator_stage.shell_agent(shlex.join(
        [validator_stage.claude_bin(), "-p", Path(prompt_file).read_text(), "--model", model,
         *config.CLAUDE_RESTRICT_ARGS, *validator_stage.cost_args()]))


def run_git(repo, *args):
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    if proc.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def write_json(path, doc):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2) + "\n")
    os.replace(tmp, path)


def commit_trailers(learning_ids):
    """Trailer lines for a commit: one Learning-Ids line listing the learnings with at least one requirement applied."""
    return [f"Learning-Ids: {','.join(learning_ids)}"]


def applied_requirements(verdicts, rows):
    """One entry per applied requirement (learning, requirement id, file, text), for the user to read beside the diff."""
    texts = {(row["id"], req["requirement_id"]): req.get("text") or "" for row in rows for req in row.get("requirements") or []}
    return [{"learning_id": verdict["learning_id"], "requirement_id": verdict.get("requirement_id"), "file": verdict["file_path"],
             "text": texts.get((verdict["learning_id"], verdict.get("requirement_id")), "")}
            for verdict in verdicts if verdict["verdict"] == "applied"]


def pick_quote(old_text, new_text, original_text=""):
    """The quote stored on a learning row as applied_quote: the longest line the edit added (trimmed, at most
    QUOTE_MAX characters), a verbatim substring of new_text. A line already in old_text is not added and never
    quoted; nor is a line found anywhere in original_text, the whole file before the edit (old_text is only the replaced
    snippet). A word changed inside a line makes that line new. None when no added line has config.QUOTE_MIN
    non-whitespace characters."""
    old_lines = {line.strip() for line in (old_text + "\n" + original_text).splitlines()}
    lines = [line.strip() for line in new_text.splitlines() if line.strip()]
    pool = [line for line in lines if line not in old_lines]
    if not pool:
        return None
    quote = max(pool, key=len)[:QUOTE_MAX].strip()
    return quote if len("".join(quote.split())) >= config.QUOTE_MIN else None


def applied_quotes(verdicts, edits, contents, originals=None):
    """{learning_id: quote} for each applied learning: from its first applied requirement whose edit gives a quote
    found in the new file text. originals maps file path to its text before the edit (read from disk when absent); a
    line already in the original file is never quoted. edits maps (learning_id, requirement_id) to the drafter's raw answer.
    An applied learning with no quote of its own takes the quote of a sibling applied on the same file in this run."""
    quotes = {}
    for verdict in verdicts:
        lid = verdict["learning_id"]
        if verdict["verdict"] != "applied" or lid in quotes:
            continue
        edit = validator_stage.requirement_drafter.parse_result(edits.get((lid, verdict.get("requirement_id")))) or {}
        if not isinstance(edit.get("new_text"), str):
            continue
        fp = verdict["file_path"]
        if originals is not None and fp in originals:
            original = originals[fp]
        else:
            try:
                original = Path(fp).expanduser().read_text()
            except OSError:
                original = ""
        quote = pick_quote(str(edit.get("old_text") or ""), edit["new_text"], original)
        if quote and quote in contents.get(verdict["file_path"], ""):
            quotes[lid] = quote
    # A learning whose edit added no line of its own (a sibling in the same shared diff already added it) borrows that
    # sibling's quote on the same file. Without a quote the write-back can never verify the row, and a change record
    # naming it exempts it from the age-out, so it would stay applied with no merged_sha for good (T-0834).
    by_file = {}
    for verdict in verdicts:
        if verdict["learning_id"] in quotes:
            by_file.setdefault(verdict["file_path"], quotes[verdict["learning_id"]])
    for verdict in verdicts:
        lid = verdict["learning_id"]
        if verdict["verdict"] == "applied" and lid not in quotes and verdict["file_path"] in by_file:
            quotes[lid] = by_file[verdict["file_path"]]
    return quotes


def row_updates(verdicts, applied_ids, quotes=None):
    """Row updates approval would make, from the dry-run verdicts. draft-failed leaves the row captured. quotes maps
    learning_id to the applied_quote saved on that row with its applied status."""
    updates, seen = [], set(applied_ids)
    for lid in applied_ids:
        updates.append({"learning_id": lid, "status": "applied"} | ({"applied_quote": quotes[lid]} if (quotes or {}).get(lid) else {}))
    for verdict in verdicts:
        lid = verdict["learning_id"]
        if lid in seen:
            continue
        if verdict["verdict"] in STATUS_FOR_VERDICT:
            updates.append({"learning_id": lid, "status": STATUS_FOR_VERDICT[verdict["verdict"]]})
            seen.add(lid)
        elif verdict["verdict"] == "retarget":
            updates.append({"learning_id": lid, "improves": verdict["suggested_improves"],
                            "improves_type": verdict.get("suggested_improves_type")})
            seen.add(lid)
    return updates


def triage_due(row, now):
    """True unless the row was triaged within the last TRIAGE_DAYS days (older, absent or unreadable triaged_at is due)."""
    stamp = parse_iso(row.get("triaged_at"))
    return stamp is None or now - stamp >= datetime.timedelta(days=TRIAGE_DAYS)


def load_untargeted(learnings):
    """Rows of the learnings file with no owner (improves null, status captured): the owner pass's input."""
    rows = []
    try:
        for line in Path(learnings).read_text().splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and null_target_retry.is_null_target(entry):
                rows.append(entry)
    except FileNotFoundError:
        pass
    return rows


def owner_agents():
    """(proposer, judge): two separate headless calls, so the judge never proposed the owner it rules on."""
    return (role_agent(null_target_retry.PROPOSER_PROMPT, config.OWNER_PROPOSER_MODEL),
            role_agent(HERE / "null_target_judge_prompt.md", config.OWNER_JUDGE_MODEL))


EMPTY_OWNER = {"owner_ids": [], "owner_skipped": [], "owner_updates": []}


def owner_stage(learnings, now, owner=None, skills_dir=None):
    """Owner pass over the due untargeted rows. Nothing is written. owner: rows -> {learning_id: slug} for rows whose
    absence anchor and judge passed; None runs null_target_retry.owner_pass with the lane's model calls (built only
    when a row is due), in parallel and bounded. Cost bound: at most config.NULL_TARGET_RETRY_MAX_ROWS rows are tried per
    pick, and a row the memo (default_retried_path) holds as unowned against the same candidates is not tried again. Rows
    over the cap wait for the next pick and are not stamped. Returns owner_ids (rows tried), owner_skipped (every other
    untargeted row: triaged within TRIAGE_DAYS, remembered as unowned, or over the cap) and owner_updates (the owner and
    the candidate -> confirmed promotion y writes)."""
    rows = load_untargeted(learnings)
    due = [row for row in rows if triage_due(row, now)]
    skills = skills_dir or validator_stage.shared_root() / "skills"
    retried_path = null_target_retry.default_retried_path()
    tried = [row for row, _cands in null_target_retry.pending_rows(
        due, null_target_retry.load_retried(retried_path), skills, config.NULL_TARGET_RETRY_MAX_ROWS,
        null_target_retry.gate_candidates)]
    if not tried:
        return {"owner_ids": [], "owner_skipped": [row["id"] for row in rows], "owner_updates": []}
    if owner is None:
        proposer, judge = owner_agents()
        owner = lambda pending: null_target_retry.owner_pass(
            pending, proposer, judge, skills, max_rows=config.NULL_TARGET_RETRY_MAX_ROWS, retried_path=retried_path,
            pmap=validator_stage.pmap)
    owners = owner(tried)
    return {"owner_ids": [row["id"] for row in tried], "owner_skipped": [row["id"] for row in rows if row not in tried],
            "owner_updates": [{"learning_id": row["id"], "improves": owners[row["id"]], "improves_type": "skill",
                               "confidence": "confirmed"} for row in tried if row["id"] in owners]}


def triage(target, learnings, validate=None, now=None, owner=None, owner_doc=None, skills_dir=None):
    """Validator-only pass over a target's captured rows, plus the owner pass over the untargeted rows. Nothing is split
    or drafted and nothing is written. Returns a triage doc: learning_ids (rows triaged), skipped (rows triaged within
    TRIAGE_DAYS), verdicts, updates (the status or retarget changes y would make) and triaged_at (the one stamp y writes
    on every triaged row), plus owner_ids, owner_skipped and owner_updates from owner_stage. validate: row -> raw validator
    answer; None uses validator_stage.validate. owner: see owner_stage. owner_doc: an owner_stage result already in hand
    (run_all_triage computes it once). An unknown verdict kind raises VerdictError."""
    validate = validate or validator_stage.validate
    now = now or datetime.datetime.now(datetime.timezone.utc)
    rows = validator_stage.load_rows(learnings, target)
    due = [row for row in rows if triage_due(row, now)]
    verdicts = []
    for row, raw in zip(due, validator_stage.pmap(lambda row: validate(row), due)):
        found, _ready = validator_stage.map_verdicts(row, raw, validator_stage.shared_root().parent)
        verdicts += found
    owner_doc = owner_doc if owner_doc is not None else owner_stage(learnings, now, owner, skills_dir)
    return dict({"kind": "triage", "target": target, "learnings": str(learnings), "learning_ids": [row["id"] for row in due],
                 "skipped": [row["id"] for row in rows if row not in due], "verdicts": verdicts,
                 "updates": row_updates(verdicts, []), "triaged_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}, **owner_doc)


def render_triage(doc):
    """One summary for the target, ending in the y/n. A target with nothing due says so and asks nothing."""
    head = (f"Triage for {doc['target']}: {len(doc['learning_ids'])} learning(s) checked, "
            f"{len(doc['skipped'])} skipped (triaged in the last {TRIAGE_DAYS} days)")
    if not doc["learning_ids"] and not doc.get("owner_ids"):
        return head + "\nNothing to triage."
    counts = {}
    for verdict in doc["verdicts"]:
        counts[verdict["verdict"]] = counts.get(verdict["verdict"], 0) + 1
    out = [head] + [f"- {kind}: {count}" for kind, count in sorted(counts.items())]
    out += [f"- {verdict['learning_id']}  {verdict['verdict']}  {verdict['reason']}" for verdict in doc["verdicts"]
            if verdict["verdict"] in STATUS_FOR_VERDICT or verdict["verdict"] == "retarget"]
    if doc.get("owner_ids"):
        owned = doc["owner_updates"]
        out.append(f"Owner pass over untargeted rows: {len(doc['owner_ids'])} checked, {len(doc.get('owner_skipped', []))} skipped "
                   f"(triaged in the last {TRIAGE_DAYS} days, remembered as unowned, or over the per-pass cap), {len(owned)} got an owner (candidate to confirmed), "
                   f"{len(doc['owner_ids']) - len(owned)} stay candidate and unowned. Nothing is applied.")
        out += [f"- {item['learning_id']}  owner  {item['improves']}" for item in owned]
    out.append("Triage these? y marks the verdicts above, assigns the owners and stamps triaged_at; n leaves every row captured. [y/n]")
    return "\n".join(out)


def apply_triage(doc, update):
    """The y: write the verdict changes and the owner-pass promotions, and stamp triaged_at on every triaged row. Never called on n."""
    changes = {item["learning_id"]: item for item in doc["updates"]}
    for lid in doc["learning_ids"]:
        change = changes.get(lid, {})
        update(lid, status=change.get("status"), improves=change.get("improves"),
               improves_type=change.get("improves_type"), triaged_at=doc["triaged_at"])
    owned = {item["learning_id"]: item for item in doc.get("owner_updates", [])}
    for lid in doc.get("owner_ids", []):
        change = owned.get(lid, {})
        update(lid, improves=change.get("improves"), improves_type=change.get("improves_type"),
               confidence=change.get("confidence"), triaged_at=doc["triaged_at"])


def run_all_triage(targets, learnings, confirm, update, work=None, validate=None, now=None, owner=None):
    """Run-all mode: triage each target as it is reached, one confirm(doc) -> bool per target that has rows due, then
    work(target) (the target's normal pipeline) before moving to the next. The owner pass over the untargeted rows runs
    once, in the first target's summary. Returns {target: "triaged"|"declined"|"none"}."""
    outcome = {}
    now = now or datetime.datetime.now(datetime.timezone.utc)
    owner_doc = owner_stage(learnings, now, owner)
    for target in targets:
        doc = triage(target, learnings, validate, now, owner_doc=owner_doc)
        if not doc["learning_ids"] and not doc["owner_ids"]:
            outcome[target] = "none"
        else:
            owner_doc = dict(EMPTY_OWNER)
            if confirm(doc):
                apply_triage(doc, update)
                outcome[target] = "triaged"
            else:
                outcome[target] = "declined"
        if work:
            work(target)
    return outcome


def propose(target, ids, learnings, repo, splitter, checker, events=None, test_case_call=None):
    """Run the pipeline without writing anything. ids: learning ids to include, or None for every eligible row.
    test_case_call: the drafter call for the test case (a prompt in, the raw answer out); None uses the real model."""
    rows = [row for row in interactive_rows(learnings, target) if ids is None or row["id"] in ids]
    pending = []  # row writes held back until approval: newly split requirements, split rejections

    def hold(learning_id, requirements=None, status=None, source=None):
        pending.append({"learning_id": learning_id, "requirements": requirements, "source": source, "status": status})

    kept = requirement_split.split_rows(rows, splitter, checker, hold, events, validator_stage.pmap) if rows else []
    proposal = {"version": "1.0", "target": target, "repo": str(Path(repo).resolve()), "learnings": str(learnings),
                "learning_ids": [row["id"] for row in kept], "pending": pending, "verdicts": [], "applied": [],
                "files": {}, "bases": {}, "updates": [], "commit_subject": "", "trailers": [], "test_case": None}
    if kept:
        verdicts, ready = [], []
        # An unknown verdict kind raises VerdictError here: nothing becomes stale by default.
        for row, raw in zip(kept, validator_stage.pmap(lambda row: validator_stage.validate(row), kept)):
            vs, rd = validator_stage.map_verdicts(row, raw, repo)
            verdicts += vs
            ready += rd
        edits = {}  # raw drafter answer per requirement, kept to pick the applied_quote from the edit's new text

        def recording_draft(row, verdict, content=None, feedback=None):
            raw = validator_stage.draft(row, verdict, content, feedback)
            edits[(row["id"], verdict.get("requirement_id"))] = raw
            return raw

        drafted, contents, _drifted = validator_stage.draft_stage(ready, draft_fn=recording_draft)
        verdicts += drafted
        applied_ids = list(dict.fromkeys(verdict["learning_id"] for verdict in verdicts if verdict["verdict"] == "applied"))
        proposal.update(verdicts=verdicts, applied=applied_requirements(verdicts, kept), files=contents,
                        updates=row_updates(verdicts, applied_ids, applied_quotes(verdicts, edits, contents)))
        proposal["bases"] = {fp: digest(Path(fp).expanduser().read_text()) for fp in contents}
        if contents and applied_ids:
            proposal["commit_subject"] = f"improve({target}): apply learnings"[:50].rstrip()
            proposal["trailers"] = commit_trailers(applied_ids)
            proposal["test_case"] = propose_test_case(target, kept, applied_ids, contents, repo, test_case_call)
    return proposal


def propose_test_case(target, kept, applied_ids, contents, repo, call=None):
    """The test case block (eval_case.propose_case) for the applied learnings, or None: the target has no real eval.json
    or an applied learning is not about a skill. Nothing is written here."""
    rows = [row for row in kept if row["id"] in applied_ids]
    if not rows or any(row.get("improves_type") != "skill" for row in rows):
        return None
    diff = "".join(file_diff(fp, text) for fp, text in contents.items())
    return eval_case.propose_case(target, rows, diff, call, repo=repo)


def propose_with_claude(target, ids, learnings, repo, events=None):
    """propose() wired to the real model calls (CLAUDE_BIN)."""
    return propose(
        target, ids, learnings, repo,
        role_agent(requirement_split.SPLITTER_PROMPT, config.SPLITTER_MODEL),
        role_agent(requirement_split.CHECKER_PROMPT, config.SPLIT_CHECKER_MODEL), events)


def file_diff(fp, new_text):
    old = Path(fp).expanduser().read_text()
    return "".join(difflib.unified_diff(old.splitlines(True), new_text.splitlines(True), f"a/{fp}", f"b/{fp}"))


def interactive_rows(learnings, target):
    """Rows the picker offers: the confirmed rows of the target plus its candidate-confidence rows (not gated). The headless
    lane keeps its confirmed-only eligibility in validator_stage."""
    rows = list(validator_stage.load_rows(learnings, target))
    seen = {row["id"] for row in rows}
    try:
        lines = Path(learnings).read_text().splitlines()
    except FileNotFoundError:
        lines = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if (isinstance(entry, dict) and entry.get("confidence") == "candidate" and entry.get("id") not in seen
                and validator_stage.is_eligible_row(dict(entry, confidence="confirmed"), target)):
            rows.append(entry)
    return rows


INFERRED_LABEL = "[inferred lesson]"


def picker_lines(rows):
    """Numbered picker lines: the problem, plus [inferred lesson] on candidate-confidence rows only."""
    return [f"  {number}. {row['problem']}" + (f" {INFERRED_LABEL}" if row.get("confidence") == "candidate" else "")
            for number, row in enumerate(rows, 1)]


def render(proposal):
    """Text for the user: requirements drafted, non-applied verdicts, one fenced diff per file. Read-only."""
    out = [f"Proposal for {proposal['target']}: {len(proposal['learning_ids'])} learning(s)", ""]
    out.append("**Requirements**")
    if proposal["applied"]:
        for entry in proposal["applied"]:
            rid = f"{entry['learning_id']}:{entry['requirement_id']}" if entry.get("requirement_id") else entry["learning_id"]
            out.append(f"- {rid}  {entry['file']}  {entry['text']}")
    else:
        out.append("- (no requirements drafted)")
    rest = [verdict for verdict in proposal["verdicts"] if verdict["verdict"] != "applied"]
    if rest:
        out += ["", "**Not applied**"]
        out += [f"- {verdict['learning_id']}  {verdict['verdict']}  {verdict['reason']}" for verdict in rest]
    # A learning with some requirements applied is marked applied and leaves the backlog: its unapplied requirements
    # survive only in the list above, so warn per learning before approval.
    applied_lids = {verdict["learning_id"] for verdict in proposal["verdicts"] if verdict["verdict"] == "applied"}
    partial = {}
    for verdict in rest:
        if verdict["learning_id"] in applied_lids:
            partial.setdefault(verdict["learning_id"], []).append(verdict.get("requirement_id") or verdict["verdict"])
    if partial:
        out += ["", "**Warning: partially applied**"]
        out += [f"- {lid} will be marked applied; not applied and leaving the backlog: {', '.join(map(str, ids))}"
                for lid, ids in partial.items()]
    out.append("")
    for number, fp in enumerate(proposal["files"], 1):
        out += [f"**{number}. `{fp}`**", "", "```diff", file_diff(fp, proposal["files"][fp]).rstrip(), "```", ""]
    if not proposal["files"]:
        out.append("No file changes.")
    out += render_test_case(proposal.get("test_case"))
    out.append("Apply? [y/n]")
    return "\n".join(out)


def describe_check(assertion):
    check = assertion.get("check")
    if not check:
        return "judged by the panel (pass/fail)"
    detail = {"regex": lambda: f"{check.get('expect', 'match')} /{check.get('pattern')}/{check.get('flags', '')}",
              "json_schema": lambda: "output validates against a JSON schema"}.get(check.get("kind"), lambda: "")()
    return f"scripted {check.get('kind')} check: {detail}"


def render_test_case(tc):
    """Lines for the test case beside the diff. Nothing when the target has no eval.json (tc is None)."""
    if not tc:
        return []
    if tc.get("dropped"):
        return [f"**Test case for `{tc['eval_path']}`**", "", f"None proposed. {tc['dropped']}", ""]
    scenario = tc["scenario"]
    out = [f"**Proposed test case for `{tc['eval_path']}`** (written only if you apply)", "",
           f"Scenario `{scenario['name']}`: {scenario['prompt']}", f"Context: {scenario['context']}",
           f"Source: {scenario.get('source_id')}; correction kind: {scenario.get('correction_kind')}; side: "
           f"{'held out' if scenario.get('held_out') else 'tuning'} (fixed once added)", "", "Assertions:"]
    out += [f"- `{assertion['name']}`: {assertion['description']} ({describe_check(assertion)})" for assertion in tc["assertions"]]
    out += ["", "```diff", file_diff(tc["eval_path"], tc["new_text"]).rstrip(), "```", "",
            "y applies the diff and the test case together. To apply the diff without the test case: "
            "`interactive_run.py apply <proposal.json> no-test-case`.", ""]
    return out


def usable_test_case(proposal, with_test_case=True):
    """The proposal's test case block when it is to be written (proposed, not dropped, not declined), else None."""
    tc = proposal.get("test_case")
    return tc if with_test_case and tc and not tc.get("dropped") and proposal["files"] else None


def check_file_targets(proposal):
    """Re-run the propose-time containment check for every key of proposal['files']: each must be a candidate path of a
    proposal learning's row and inside the repo, so an edited proposal.json cannot write elsewhere."""
    if not proposal["files"]:
        return
    ids = set(proposal["learning_ids"])
    rows = [row for row in interactive_rows(proposal["learnings"], proposal["target"]) if row["id"] in ids]
    for fp in proposal["files"]:
        if not any(validator_stage.contained_target(row, fp, proposal["repo"]) for row in rows):
            raise RuntimeError(f"{fp} is not a valid target inside the repo; run propose again")


def spawn_benchmark(skill, sha, repo, base=None):
    """Start `lane_benchmark.py commit <skill> <sha> [--base <base>]` detached (own session, no stdin, output to the lane
    state dir's benchmark-commit.log) and return at once. The one place a benchmark is started; the post-merge hook
    never calls it. lane_benchmark holds a run lock, so several spawned benchmarks run one at a time."""
    log = config.open_private_append(Path(config.state_dir()) / "benchmark-commit.log")
    argv = [sys.executable, str(HERE / "lane_benchmark.py"), "commit", skill, sha, "--repo", str(repo)]
    if base:
        argv += ["--base", base]
    with log:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, cwd=str(repo))


def pending_path():
    return Path(config.state_dir()) / config.BENCHMARK_PENDING_FILE


@contextlib.contextmanager
def _pending_locked(path):
    """Exclusive flock on <path>.lock around a read-modify-write of the pending file."""
    config.ensure_private_dir(Path(path).parent)
    fd = os.open(str(path) + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def load_pending(path=None):
    """Pending session benchmarks {skill: {"base", "head", "repo"}}; {} when none."""
    data = config.read_json(path or pending_path())
    return data if isinstance(data, dict) else {}


def _save_pending(path, doc):
    config.write_private_atomic(path, json.dumps(doc, indent=2, sort_keys=True) + "\n")


def _start(spawn, skill, entry):
    """Spawn one session benchmark. Never raises: a failed start is reported on stderr and returns False."""
    try:
        spawn(skill, entry["head"], entry["repo"], entry["base"])
    except Exception as error:  # noqa: BLE001 - the commits and row updates are done; a failed start must not undo them
        print(f"warning: background benchmark not started: {error}", file=sys.stderr)
        return False
    return True


def record_benchmark(proposal, sha, git=None, spawn=None, path=None):
    """Queue the apply commit for the session's one benchmark. Starts no model run (see flush_benchmarks).

    A scorable skill with no pending entry gets {"base": "<sha>^" resolved, "head": sha, "repo"}; a later apply in the
    same repo moves "head" forward, keeping "base", so the whole session is scored once as base..head. When the
    pending head is not an ancestor of sha (another branch), that older entry is started now and a fresh one begins.
    Returns True when queued. Never raises."""
    skill = proposal["target"]
    if not sha or eval_case.eligible(skill) is None:
        return False
    git = git or run_git
    path = Path(path or pending_path())
    repo = str(proposal["repo"])
    try:
        with _pending_locked(path):
            doc = load_pending(path)
            entry = doc.get(skill)
            if entry and entry.get("repo") == repo:
                try:
                    git(repo, "merge-base", "--is-ancestor", entry["head"], sha)
                    entry["head"] = sha
                except RuntimeError:
                    _start(spawn or spawn_benchmark, skill, entry)
                    entry = None
            elif entry:
                _start(spawn or spawn_benchmark, skill, entry)
                entry = None
            if entry is None:
                entry = {"base": git(repo, "rev-parse", sha + "^"), "head": sha, "repo": repo}
            doc[skill] = entry
            _save_pending(path, doc)
    except Exception as error:  # noqa: BLE001 - the commit and row updates are done; a failed queue must not undo them
        print(f"warning: background benchmark not queued: {error}", file=sys.stderr)
        return False
    return True


def flush_benchmarks(spawn=None, path=None, skills=None):
    """Start one background benchmark per pending skill (base..head) and clear those entries. skills limits the flush.
    Returns [(skill, base, head)] for each benchmark started. Run once at the end of an /improve-skill-learnings session."""
    path = Path(path or pending_path())
    started = []
    with _pending_locked(path):
        doc = load_pending(path)
        for skill in sorted(doc):
            if skills and skill not in skills:
                continue
            entry = doc.pop(skill)
            if _start(spawn or spawn_benchmark, skill, entry):
                started.append((skill, entry["base"], entry["head"]))
        _save_pending(path, doc)
    return started


def apply(proposal, update, git=None, with_test_case=True, spawn=None, pending=None):
    """After approval only. Files (the test case in the skill's eval.json with them unless with_test_case is False), one
    commit, then the row updates, then (scorable skill only) the commit is queued for the session's one background
    benchmark (record_benchmark; `interactive_run.py benchmark` starts it). No model run starts here.
    Every file is checked before any is written. Returns the commit sha or None. spawn(skill, sha, repo, base) starts a
    benchmark only when an older pending entry must be started (default spawn_benchmark); pending is the pending file
    path. Tests inject both."""
    git = git or run_git
    repo = proposal["repo"]
    for fp, base in proposal["bases"].items():
        if digest(Path(fp).expanduser().read_text()) != base:
            raise RuntimeError(f"{fp} changed since the proposal was made; run propose again")
    check_file_targets(proposal)
    tc = usable_test_case(proposal, with_test_case)
    if tc:
        path = Path(tc["eval_path"])
        if not path.resolve().is_relative_to(Path(repo).resolve()):
            raise RuntimeError(f"{path} is outside the repo; run propose again")
        # Pin to the one eval.json this target is eligible for (config.scorable, via eval_case.eligible), like check_file_targets does for files.
        pinned = eval_case.eligible(proposal["target"])
        if pinned is None or path.resolve() != pinned.resolve():
            raise RuntimeError(f"{path} is not the eval.json for {proposal['target']}; run propose again")
        if not path.is_file() or digest(path.read_text()) != tc["base"]:
            raise RuntimeError(f"{path} changed since the proposal was made; run propose again")
        errors = eval_case.revalidate(tc)
        if errors:
            raise RuntimeError(f"the test case for {path} no longer validates: {errors[0]}")
    sha = None
    if proposal["files"]:
        for fp, text in proposal["files"].items():
            Path(fp).expanduser().write_text(text)
        staged = [str(Path(file).expanduser()) for file in proposal["files"]]
        if tc:
            eval_case.write_atomic(tc["eval_path"], tc["new_text"])
            staged.append(tc["eval_path"])
        git(repo, "add", "--", *staged)
        git(repo, "commit", "-q", "-m", proposal["commit_subject"], "-m", "\n".join(proposal["trailers"]))
        sha = git(repo, "rev-parse", "HEAD")
    for pending_item in proposal["pending"]:
        if pending_item["requirements"] is not None:
            update(pending_item["learning_id"], requirements=pending_item["requirements"], source=pending_item["source"])
        if pending_item["status"]:
            update(pending_item["learning_id"], status=pending_item["status"])
    applied_at = now_iso()  # one stamp for the whole apply; only rows moving to applied get it
    for update_fields in proposal["updates"]:
        update(update_fields["learning_id"], status=update_fields.get("status"), improves=update_fields.get("improves"),
               improves_type=update_fields.get("improves_type"), applied_quote=update_fields.get("applied_quote"),
               applied_at=applied_at if update_fields.get("status") == "applied" else None)
    record_benchmark(proposal, sha, git=git, spawn=spawn, path=pending)
    return sha


def repo_shared_root(repo="."):
    """Point LANE_SHARED_ROOT at <repo>/claude-code-shared when unset, so candidate paths resolve inside the repo being
    changed (a linked worktree) instead of the home-directory default. Returns the repo path used."""
    root = Path(repo).resolve()
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=root, capture_output=True, text=True).stdout.strip()
    root = Path(top) if top else root
    if "LANE_SHARED_ROOT" not in os.environ and (root / "claude-code-shared").is_dir():
        os.environ["LANE_SHARED_ROOT"] = str(root / "claude-code-shared")
    return root


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    usage = ("usage: interactive_run.py propose <target> <ids|all> <proposal.json> | show <proposal.json> | "
             "apply <proposal.json> [no-test-case] | pick <target> <triage.json> | list <target> | benchmark [<target>]")
    if not argv:
        sys.exit(usage)
    cmd, rest = argv[0], argv[1:]
    if cmd == "propose" and len(rest) == 3:
        target, ids, out = rest
        wanted = None if ids == "all" else [item for item in ids.split(",") if item]
        proposal = propose_with_claude(target, wanted, learnings_path(), repo_shared_root("."))
        write_json(out, proposal)
        print(render(proposal))
        return 0
    if cmd == "show" and len(rest) == 1:
        print(render(json.loads(Path(rest[0]).read_text())))
        return 0
    if cmd == "pick" and len(rest) == 2:
        target, out = rest
        repo_shared_root(".")
        doc = triage(target, learnings_path())
        write_json(out, doc)
        print(render_triage(doc))
        return 0
    if cmd == "list" and len(rest) == 1:
        print("\n".join(picker_lines(interactive_rows(learnings_path(), rest[0]))))
        return 0
    if cmd == "apply" and len(rest) in (1, 2) and rest[1:] in ([], ["no-test-case"]):
        proposal = json.loads(Path(rest[0]).read_text())
        if proposal.get("kind") == "triage":
            apply_triage(proposal, make_updater(proposal["learnings"]))
            print(f"triaged {len(proposal['learning_ids'])} learning(s)")
            return 0
        repo_shared_root(proposal["repo"])
        sha = apply(proposal, make_updater(proposal["learnings"]), with_test_case=len(rest) == 1)
        print(f"committed {sha}" if sha else "no file changes; learning rows updated")
        return 0
    if cmd == "benchmark" and len(rest) <= 1:
        started = flush_benchmarks(skills=set(rest) or None)
        for skill, base, head in started:
            print(f"benchmark started: {skill} {base[:12]}..{head[:12]}")
        if not started:
            print("no pending benchmark")
        return 0
    sys.exit(usage)


if __name__ == "__main__":
    sys.exit(main())
