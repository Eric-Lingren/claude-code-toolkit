#!/usr/bin/env python3
# validator_stage.py: the validator and drafter stages of the learnings lane, used by interactive_run.
# What: picks the eligible rows of one target (is_eligible_row, load_rows), fills validator_prompt.md for one row and
#   asks the validator for verdicts (validate: 2 attempts, malformed output raises, never becomes stale), and maps each
#   verdict kind to a status (map_verdicts). Then drafts what map_verdicts left ready (draft_stage, below).
# Drafting (draft_stage): the ready requirements are grouped by file; one file's requirements are drafted one at a time,
#   each seeing the file as the earlier edits left it, and different files in parallel (LANE_CLAUDE_WORKERS, default 4).
#   An edit names old_text, which must occur exactly once in the file; a miss is sent back once with the script's error,
#   then the requirement is draft-failed. If any edit to a contracts/*.md file touches a backticked field its sibling
#   schema (<name>.json or <name>-schema.json) defines, the whole batch goes to needs-human-review (contract-drift) and
#   nothing is returned to write. Nothing is written here: draft_stage returns the new file contents for the caller.
#   Outcome mapping per requirement: edit -> applied   already_present (quote confirmed) -> stale
#   cannot_do -> draft-failed ("cannot_do: <code>")   anything else the drafter returns -> draft-failed.
# Model calls: CLAUDE_BIN (default `claude`) is invoked as `$CLAUDE_BIN -p PROMPT --model M <config.CLAUDE_RESTRICT_ARGS>`
#   (Read, Grep, Glob only, dontAsk). A nonzero exit or a timeout (CLAUDE_CALL_TIMEOUT_S, default 600; the whole process
#   group is killed) raises ClaudeCallError. shell_agent is the same contract for a shell command fed JSON on stdin.
# Status mapping (map_verdicts), per requirement:
#   already_present (quote found in file)  -> stale          already_present (quote rejected) -> needs-human-review
#   valid / partial with a candidate path  -> ready (the caller drafts it; nothing is emitted here)
#   valid / partial outside the candidates -> draft-failed   valid / partial with no path -> needs-human-review
#   misrouted with a usable target         -> retarget       misrouted without one -> invalid
#   invalid / no_applicable_target         -> invalid        no_longer_relevant -> stale
#   An unknown verdict kind raises requirement_verdicts.VerdictError.
import json
import os
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_d = Path(__file__).resolve().parent
VALIDATOR_PROMPT = _d / "validator_prompt.md"
DEFAULT_LEARNINGS = _d.parent.parent / "learnings" / "unified-learnings.jsonl"

HERE = _d
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", _d / "config.py")
procgroup = load_module("procgroup", _d / "procgroup.py")
lane_cost = load_module("lane_cost", _d / "lane_cost.py")
requirement_verdicts = load_module("requirement_verdicts", _d / "requirement_verdicts.py")
requirement_drafter = load_module("requirement_drafter", _d / "requirement_drafter.py")

# Bounded pool for per-file drafting; LANE_CLAUDE_WORKERS overrides.
CLAUDE_WORKERS = max(1, int(os.environ.get("LANE_CLAUDE_WORKERS", "4")))
CALL_TIMEOUT_S = 600
STDERR_TAIL_CHARS = 300
VALIDATE_ATTEMPTS = 2
TYPE_DIRS = ("skill", "agent", "process", "contract")
# What a retarget verdict must name: a plain slug and a known type.
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
TYPES = set(TYPE_DIRS)


class ClaudeCallError(RuntimeError):
    """A model subprocess exited nonzero or timed out; its output is not a usable answer."""


def call_timeout():
    return float(os.environ.get("CLAUDE_CALL_TIMEOUT_S", CALL_TIMEOUT_S))


def model_in(cmd):
    """The --model value in a claude command (string or argv list), or None."""
    try:
        argv = shlex.split(cmd) if isinstance(cmd, str) else list(cmd)
    except ValueError:
        return None
    return argv[argv.index("--model") + 1] if "--model" in argv[:-1] else None


def shell_agent(cmd):
    """Callable(request) running the shell command `cmd` with the request as JSON on stdin; returns its parsed JSON ({} if unparseable).
    The answer is read with parse_json, so a fenced or prefaced JSON object still counts after the call is paid for."""
    def run(request):
        try:
            proc = procgroup.run_killpg(cmd, shell=True, input=json.dumps(request), text=True, timeout=call_timeout())
        except subprocess.TimeoutExpired:
            raise ClaudeCallError(f"agent command timed out after {call_timeout()}s")
        if proc.returncode:
            raise ClaudeCallError(
                f"agent command exited {proc.returncode}: {procgroup.output_tail(proc, STDERR_TAIL_CHARS)}")
        try:
            return parse_json(lane_cost.unwrap(proc.stdout, model_in(cmd)))  # a claude json envelope is unwrapped, its cost recorded
        except ValueError:
            return {}
    return run


def shared_root():
    return Path(os.environ.get("LANE_SHARED_ROOT", "~/.dotfiles/claude-code-shared")).expanduser()


def claude_bin():
    return os.environ.get("CLAUDE_BIN", "claude")


def fill(template, values):
    """Single pass: a value that itself contains `{other_key}` is not substituted again."""
    return re.sub(r"\{(\w+)\}", lambda match: str(values[match.group(1)]) if match.group(1) in values else match.group(0), template)


def cost_args():
    """--output-format json (the result envelope carries total_cost_usd) only when cost tracking was asked for."""
    return ["--output-format", "json"] if os.environ.get(lane_cost.COST_FILE_ENV) else []


def call_claude(prompt, model, stdin=None, cwd=None):
    """One headless claude -p call. model is required: callers pass a config.*_MODEL constant. cwd: the working dir."""
    cmd = [claude_bin(), "-p", prompt, "--model", model, *config.CLAUDE_RESTRICT_ARGS, *cost_args()]
    try:
        completed = procgroup.run_killpg(cmd, input=stdin, text=True, timeout=call_timeout(), cwd=cwd)
    except subprocess.TimeoutExpired:
        raise ClaudeCallError(f"claude -p timed out after {call_timeout()}s")
    if completed.returncode:
        raise ClaudeCallError(f"claude -p exited {completed.returncode}: {procgroup.output_tail(completed)}")
    return lane_cost.unwrap(completed.stdout, model)


def parse_json(text):
    try:
        return json.loads(text)
    except ValueError:
        pass
    match = re.search(r"\{.*\}", text, re.S)
    if match:
        try:
            return json.loads(match.group(0))
        except ValueError:
            pass
    return {}


# --- eligibility ---------------------------------------------------------------------------------------------------

def is_eligible_row(row, target):
    """A confirmed learning of `target` that no run has settled yet (status absent or captured)."""
    return (row.get("confidence") == "confirmed" and row.get("status") in (None, "captured")
            and bool(row.get("improves")) and row.get("improves") == target)


def load_rows(path, target):
    """Eligible rows of `target` in the learnings file; a missing file and unparseable lines are skipped."""
    rows = []
    try:
        for line in Path(path).read_text().splitlines():
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and is_eligible_row(entry, target):
                rows.append(entry)
    except FileNotFoundError:
        pass
    return rows


# --- the validator call --------------------------------------------------------------------------------------------

def lane_script_files():
    """Files of the lane itself (the config.LANE_TARGET target): every script, shell script and json contract."""
    base = shared_root() / "scripts" / Path(config.LANE_SCRIPTS_PREFIX).name
    return sorted(str(path) for path in base.iterdir() if path.is_file() and path.suffix in (".py", ".sh", ".json"))


def type_paths(slug, improves_type):
    """Candidate files for a target slug, the row's improves_type first."""
    if slug == config.LANE_TARGET:
        return lane_script_files()
    if not isinstance(slug, str) or not SLUG_RE.fullmatch(slug) or ".." in slug:
        return []
    root = shared_root()
    paths = {
        "skill": [root / "skills" / slug / "SKILL.md"],
        "agent": sorted(root.glob(f"agents/**/{slug}.md")) or [root / "agents" / f"{slug}.md"],
        "process": [root / "resources" / f"{slug}.md", root / "resources" / f"{slug}.json"],
        "contract": [root / "contracts" / f"{slug}.json", root / "contracts" / f"{slug}.md"],
    }
    order = [improves_type] + [type_name for type_name in TYPE_DIRS if type_name != improves_type] if improves_type in paths else list(TYPE_DIRS)
    subdir = {"skill": "skills", "agent": "agents", "process": "resources", "contract": "contracts"}
    return [str(path) for type_name in order for path in paths[type_name]
            if path.resolve().is_relative_to((root / subdir[type_name]).resolve())]


def validate(row):
    """Raw validator answer for one row: {"id", "verdicts": [per requirement]} (requirement_verdicts.normalize checks it)."""
    slug = row.get("improves") or row.get("reported_by")
    cands = type_paths(slug, row.get("improves_type")) if slug else []
    prompt = fill(VALIDATOR_PROMPT.read_text(),
                  {"id": row["id"], "improves": row.get("improves"), "improves_type": row.get("improves_type"),
                   "problem": row.get("problem"), "lesson": row.get("lesson"), "fix": row.get("fix"),
                   "requirements": json.dumps(row.get("requirements") or [], indent=2),
                   "path_candidates": "\n".join(cands)})
    # Malformed validator output is a failed call, not a verdict: retry, then raise. Never map it to stale.
    for _ in range(VALIDATE_ATTEMPTS):
        answer = parse_json(call_claude(prompt, config.VALIDATOR_MODEL))
        if answer.get("id") == row["id"] and ("verdict" in answer or "verdicts" in answer):
            return answer
    raise ClaudeCallError(f"malformed validator output for {row['id']} after {VALIDATE_ATTEMPTS} attempts")


# --- verdict kind to status ----------------------------------------------------------------------------------------

def contained_target(row, file_path, repo):
    """Resolved path when file_path is a candidate for the row and inside repo; else None."""
    if not file_path or not isinstance(file_path, str):
        return None
    slug = row.get("improves") or row.get("reported_by")
    cands = {Path(cand_path).expanduser().resolve() for cand_path in (type_paths(slug, row.get("improves_type")) if slug else [])}
    fp = Path(file_path).expanduser().resolve()
    if fp not in cands or not fp.is_relative_to(Path(repo).resolve()):
        return None
    return fp


def usable_retarget(res):
    """True when a misrouted verdict names a valid slug and type."""
    slug = res.get("suggested_improves")
    return (isinstance(slug, str) and bool(SLUG_RE.fullmatch(slug)) and ".." not in slug
            and res.get("suggested_improves_type") in TYPES)


def rid_of(res):
    return {"requirement_id": res["requirement_id"]} if res.get("requirement_id") else {}


def map_verdicts(row, raw, repo, cluster_id=None):
    """(verdicts, ready) for one row from the validator's raw answer.

    verdicts: dicts {"learning_id", "verdict", "reason", ...} (plus "cluster_id" when given) for every requirement that
    ended here. ready: [(row, res)] for the valid/partial requirements whose file_path is a candidate inside repo;
    res["file_path"] is rewritten to the resolved path. Raises requirement_verdicts.VerdictError on a bad answer."""
    lid = row["id"]
    verdicts, ready = [], []

    def add_verdict(verdict, reason, **kw):
        head = {"learning_id": lid} | ({"cluster_id": cluster_id} if cluster_id is not None else {})
        verdicts.append(dict(head, verdict=verdict, reason=reason, **kw))

    for res in requirement_verdicts.normalize(row, raw):
        kind, reason, fp = res["verdict"], res.get("reason") or "", res.get("file_path")
        extra = rid_of(res)
        if kind == "already_present":
            if fp:
                safe = contained_target(row, fp, repo)
                fp = str(safe) if safe else fp
                res["file_path"] = fp
            check = requirement_verdicts.check_already_present(res)
            if not check["ok"]:
                add_verdict("needs-human-review", "already_present_rejected: " + check["reason"], file_path=fp, **extra)
            else:
                add_verdict("stale", "already_present", file_path=fp, quote=res["quote"], **extra)
        elif kind in ("valid", "partial") and fp:
            safe = contained_target(row, fp, repo)
            if safe is None:
                add_verdict("draft-failed", "file_path_outside_worktree_or_candidates", file_path=str(fp), **extra)
                continue
            res["file_path"] = str(safe)
            ready.append((row, res))
        elif kind == "misrouted" and not usable_retarget(res):
            # Wrong target but nowhere valid to send it: drop it rather than emit a retarget nobody can follow.
            add_verdict("invalid", reason or "misrouted", file_path=fp, **extra)
        elif kind == "misrouted":
            add_verdict("retarget", reason or "misrouted", file_path=fp, suggested_improves=res["suggested_improves"],
              suggested_improves_type=res.get("suggested_improves_type"), **extra)
        elif kind in ("invalid", "no_applicable_target"):
            add_verdict("invalid", reason or kind, file_path=fp, **extra)
        elif kind == "no_longer_relevant":
            add_verdict("stale", reason or "no_longer_relevant", file_path=fp, **extra)
        else:
            # valid/partial with no file_path: nothing to draft against and no evidence either way.
            add_verdict("needs-human-review", f"{kind}_without_file_path", **extra)
    return verdicts, ready


# --- drafting ------------------------------------------------------------------------------------------------------

def pmap(fn, items):
    """Ordered map over items on a small worker pool; first exception propagates."""
    items = list(items)
    if len(items) < 2 or CLAUDE_WORKERS < 2:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(max_workers=min(CLAUDE_WORKERS, len(items))) as ex:
        return list(ex.map(fn, items))


def draft(row, verdict, content=None, feedback=None):
    """Raw drafter answer for ONE requirement (requirement_drafter checks it). content is the file as edited so far."""
    fp = Path(verdict["file_path"]).expanduser()
    req = next((requirement for requirement in row.get("requirements") or [] if requirement["requirement_id"] == verdict.get("requirement_id")), None)
    prompt = requirement_drafter.build_prompt(row, req, verdict, fp, fp.read_text() if content is None else content, feedback)
    return call_claude(prompt, config.DRAFTER_MODEL)


def changed_lines(diff):
    return [line for line in diff.splitlines() if line[:1] in "+-" and not line.startswith(("+++", "---"))]


def edit_as_diff(edit):
    """The edit's old/new text as -/+ lines, the shape changed_lines reads."""
    return "\n".join([f"-{line}" for line in edit["old_text"].splitlines()] + [f"+{line}" for line in edit["new_text"].splitlines()])


def contract_drift(file_path, diff):
    """True when a contracts/*.md edit touches a backticked field the JSON schema counterpart still defines."""
    md_path = Path(file_path)
    if md_path.suffix != ".md" or md_path.parent.name != "contracts":
        return False
    fields = set()
    for line in changed_lines(diff):
        fields.update(re.findall(r"`([A-Za-z_][\w.]*)`", line))
    if not fields:
        return False
    for cand in (md_path.with_suffix(".json"), md_path.with_name(md_path.stem + "-schema.json")):
        if cand.exists():
            schema = cand.read_text()
            if any(f'"{field}"' in schema for field in fields):
                return True
    return False


def draft_ready(ready, draft_fn=None):
    """Draft the `ready` pairs from map_verdicts: {file_path: ([((row, res), result)], final_content)}.

    One requirement at a time, in order, per file (each draft sees the file as the earlier edits left it); different
    files draft in parallel. result is requirement_drafter's: status edit / already_present / cannot_do / not_done."""
    draft_fn = draft_fn or draft
    by_file = {}
    for row, res in ready:
        by_file.setdefault(res["file_path"], []).append((row, res))

    def draft_one_file(fp):
        return requirement_drafter.draft_file(
            lambda item, content, feedback: draft_fn(item[0], item[1], content, feedback),
            Path(fp).expanduser().read_text(), by_file[fp])

    files = list(by_file)
    return dict(zip(files, pmap(draft_one_file, files)))


def draft_stage(ready, cluster_id=None, draft_fn=None):
    """(verdicts, contents, drifted) for the `ready` pairs from map_verdicts. Writes nothing.

    verdicts: dicts shaped like map_verdicts' (learning_id, verdict, reason, file_path, requirement_id when set, quote
    for stale), one per requirement. contents: {file_path: new text} for every file with at least one edit. drifted:
    True when a contract edit drifted from its schema; then every edit became needs-human-review (contract-drift) and
    contents is empty. A requirement the drafter could not do is draft-failed and leaves its file as it was."""
    drafted = draft_ready(ready, draft_fn)
    verdicts = []

    def add_verdict(lid, verdict, reason, **kw):
        head = {"learning_id": lid} | ({"cluster_id": cluster_id} if cluster_id is not None else {})
        verdicts.append(dict(head, verdict=verdict, reason=reason, **kw))

    edits = [(row, res, edit_as_diff(out)) for fp in drafted for (row, res), out in drafted[fp][0] if out["status"] == "edit"]
    if any(contract_drift(res["file_path"], diff) for _, res, diff in edits):
        for row, res, _ in edits:
            add_verdict(row["id"], "needs-human-review", "contract-drift", file_path=res["file_path"], **rid_of(res))
        return verdicts, {}, True

    contents = {}
    for fp, (results, final) in drafted.items():
        for (row, res), out in results:
            status, extra = out["status"], rid_of(res)
            if status == "edit":
                contents[fp] = final
                add_verdict(row["id"], "applied", "ok", file_path=fp, **extra)
            elif status == "already_present":
                add_verdict(row["id"], "stale", "already_present", file_path=fp, quote=out["quote"], **extra)
            elif status == "cannot_do":
                add_verdict(row["id"], "draft-failed", "cannot_do: " + out["reason"], file_path=fp, **extra)
            else:
                add_verdict(row["id"], "draft-failed", out["reason"], file_path=fp, **extra)
    return verdicts, contents, False
