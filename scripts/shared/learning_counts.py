"""learning_counts.py: small per-status counts of unified-learnings.jsonl, kept in a state file beside the log.

What: the post-merge metrics line needs applied / pending / stale / needs-review counts (overall and per target skill)
and the distinct PR urls of rejected rows. Reading the whole log (1+ MB) for that on every pull is wasteful, so the counts
live in <learnings dir>/.status-counts.json. The file is derived data: gitignored, never pushed, and always rebuildable
from the log.

State file: {"version": 1, "log": [size, mtime_ns], "counts": {"total": {...}, "by_skill": {...},
"rejected_prs": {pr_url: rows}, "line": {...}}}. "log" is the fingerprint of the log the counts describe.

Readers: load(dir) returns the counts; a missing, unreadable, wrong-version or stale file (its fingerprint differs from
the log's, e.g. after a pull or a rewrite-evidence-paths run) is rebuilt from the log and stored again. It raises OSError
when the log itself is unreadable.
Writers: after writing the log, log-learning.py and update-learning.py call note_write(dir, before, added, removed) with
the log's fingerprint from before their write and the rows they added and the old versions of the rows they replaced.
When the state file was current before the write, the delta is applied and the file re-stamped with the new
fingerprint; otherwise nothing is written and the next load() rebuilds. A writer never fails because of this file.

Rule for what a row counts as (the one lane_status.learning_metrics always used): applied; pending = captured, no
status or clustered:<issue#>; stale; needs-human-review. Rejected and invalid rows are in none of the four. A row with
no `improves` goes under "unassigned". Rejected rows with a pr_url and no pr_process_close feed rejected_prs.

Line counts (the post-merge metrics line): "line" = {applied, verified, recurred}. applied = status applied and no
merged_sha; verified = status applied and a merged_sha set (write-back keeps status applied and stamps merged_sha);
recurred = rows whose attribution_tag has kind recurrence_of.

Concurrency: a writer holds the log's flock while it calls note_write, so two writers do not interleave. Readers take no
lock: load() stores a rebuild only when the log's fingerprint is the same before and after its read, so a write that
lands mid-read is never stamped as current. A rewrite by
some other tool between a writer's write and its fingerprint read is the one gap; the stamped fingerprint would then
describe the later log. No tool in this repo does that outside the lock (rewrite-evidence-paths takes it too).
"""
import json
import os
import tempfile
from pathlib import Path

LOG_NAME = "unified-learnings.jsonl"
STATE_NAME = ".status-counts.json"
VERSION = 3
KEYS = ("applied", "pending", "stale", "needs_review")
PENDING_STATUSES = ("captured", None)  # plus clustered:<issue#>
LINE_KEYS = ("applied", "verified", "recurred")


def line_key(row):
    """Which of LINE_KEYS a row's applied/verified state counts under, or None."""
    if row.get("status") != "applied":
        return None
    return "verified" if row.get("merged_sha") else "applied"


def _blank():
    return {key: 0 for key in KEYS}


def count_key(row):
    """Which of KEYS a row counts under, or None (rejected, invalid and unknown statuses)."""
    status = row.get("status")
    if status == "applied":
        return "applied"
    if status in PENDING_STATUSES or str(status).startswith("clustered:"):
        return "pending"
    if status == "stale":
        return "stale"
    if status == "needs-human-review":
        return "needs_review"
    return None


def rejected_pr_url(row):
    """The lane PR url a rejected row stands for, or None (not rejected, process close, hand-rejected with no pr_url)."""
    if row.get("status") != "rejected" or row.get("pr_process_close") or not row.get("pr_url"):
        return None
    return row["pr_url"]


def _fresh():
    return {"total": _blank(), "by_skill": {}, "rejected_prs": {}, "line": {key: 0 for key in LINE_KEYS}}


def _apply(counts, row, sign):
    key = count_key(row)
    if key:
        counts["total"][key] += sign
        skill = counts["by_skill"].setdefault(row.get("improves") or "unassigned", _blank())
        skill[key] += sign
        if not any(skill.values()):
            del counts["by_skill"][row.get("improves") or "unassigned"]
    for key in (line_key(row), "recurred" if (row.get("attribution_tag") or {}).get("kind") == "recurrence_of" else None):
        if key:
            counts["line"][key] += sign
    url = rejected_pr_url(row)
    if url:
        left = counts["rejected_prs"].get(url, 0) + sign
        if left > 0:
            counts["rejected_prs"][url] = left
        else:
            counts["rejected_prs"].pop(url, None)


def _public(counts):
    return {"total": dict(counts["total"]),
            "by_skill": {skill: dict(counts["by_skill"][skill]) for skill in sorted(counts["by_skill"])},
            "rejected_prs": sorted(counts["rejected_prs"]), "line": dict(counts["line"])}


def count_rows(rows):
    """Counts of the rows: {"total": {...}, "by_skill": {skill: {...}} (sorted), "rejected_prs": [sorted distinct urls]}."""
    counts = _fresh()
    for row in rows:
        if isinstance(row, dict):
            _apply(counts, row, 1)
    return _public(counts)


def fingerprint(path):
    """[size, mtime_ns] of the log at path, or None when it does not exist."""
    try:
        return stat_fingerprint(os.stat(path))
    except OSError:
        return None


def stat_fingerprint(st):
    return [st.st_size, st.st_mtime_ns]


def _log_path(learnings_dir):
    return Path(learnings_dir) / LOG_NAME


def _state_path(learnings_dir):
    return Path(learnings_dir) / STATE_NAME


def _read_rows(path):
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict):
                rows.append(row)
    return rows


def rebuild_counts(learnings_dir):
    """Counts computed from the whole log, without touching the state file. Raises OSError when the log is unreadable."""
    return count_rows(_read_rows(_log_path(learnings_dir)))


def _store(learnings_dir, log_fingerprint, counts):
    """Write the state file for a log with this fingerprint. Best effort: the counts are derived data."""
    payload = {"version": VERSION, "log": log_fingerprint, "counts": counts}
    path = _state_path(learnings_dir)
    try:
        fd, tmp = tempfile.mkstemp(prefix=STATE_NAME + ".", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, separators=(",", ":"))
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        return False
    return True


def _read_state(learnings_dir):
    """(fingerprint, internal counts) from the state file, or None when it is missing or unusable."""
    try:
        data = json.loads(_state_path(learnings_dir).read_text(encoding="utf-8"))
        counts = data["counts"]
        if data["version"] != VERSION or not isinstance(data["log"], list):
            return None
        total = {key: int(counts["total"][key]) for key in KEYS}
        by_skill = {str(skill): {key: int(vals[key]) for key in KEYS} for skill, vals in counts["by_skill"].items()}
        rejected = {str(url): int(count) for url, count in counts["rejected_prs"].items()}
        line = {key: int(counts["line"][key]) for key in LINE_KEYS}
        return data["log"], {"total": total, "by_skill": by_skill, "rejected_prs": rejected, "line": line}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _stored_form(internal):
    return {"total": internal["total"],
            "by_skill": {skill: internal["by_skill"][skill] for skill in sorted(internal["by_skill"])},
            "rejected_prs": dict(sorted(internal["rejected_prs"].items())), "line": internal["line"]}


def _rebuild_internal(learnings_dir):
    counts = _fresh()
    path = _log_path(learnings_dir)
    # Fingerprint before the read, and again after it: the counts are stamped (and stored) only when the log did not
    # change in between. A write that lands during the read may or may not be in the counts, and a writer's note_write
    # would apply its delta again to a state stamped with the pre-write fingerprint.
    log_fp = fingerprint(path)
    for row in _read_rows(path):
        _apply(counts, row, 1)
    if fingerprint(path) != log_fp:
        log_fp = None
    return log_fp, counts


def load(learnings_dir):
    """The counts for the log in learnings_dir, from the state file when current, else rebuilt from the log.

    Returns {"total": {...}, "by_skill": {skill: {...}}, "rejected_prs": [sorted urls]}. Raises OSError when the log
    is unreadable."""
    current = fingerprint(_log_path(learnings_dir))
    state = _read_state(learnings_dir)
    if state is not None and current is not None and state[0] == current:
        return _public(state[1])
    log_fp, counts = _rebuild_internal(learnings_dir)
    if log_fp is not None:
        _store(learnings_dir, log_fp, _stored_form(counts))
    return _public(counts)


def note_write(learnings_dir, before, added=(), removed=()):
    """Keep the state file current after a writer changed the log. Never raises.

    before: fingerprint() of the log from before the write (None when the log did not exist). added / removed: rows
    the write added, and the old versions of rows it replaced. Applied only when the state file described the log
    as it was before the write (a missing or empty log counts as zero rows); otherwise it is left for load() to rebuild."""
    try:
        after = fingerprint(_log_path(learnings_dir))
        if after is None:
            return False
        if before is None or before[0] == 0:  # no log, or an empty one: nothing to have counted
            counts = _fresh()
        else:
            state = _read_state(learnings_dir)
            if state is None or state[0] != list(before):
                return False
            counts = state[1]
        for row in removed:
            if isinstance(row, dict):
                _apply(counts, row, -1)
        for row in added:
            if isinstance(row, dict):
                _apply(counts, row, 1)
        return _store(learnings_dir, after, _stored_form(counts))
    except Exception:  # noqa: BLE001 - a writer must never fail on derived data
        return False
