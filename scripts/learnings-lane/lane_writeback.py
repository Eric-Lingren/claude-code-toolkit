#!/usr/bin/env python3
"""lane_writeback.py: verify applied learnings from change records and copy the outcome onto the learning rows.

What: read the change records (attribution/change-records/*.json) whose lane is learnings. Each record names its
  learning ids in source_refs (the "Learning-Ids:" commit trailers, collected by write-change-records.py) and its
  merged_sha, so one path covers a direct commit on main (interactive apply), a squash merge and a merge PR. No gh
  call is made. For each member learning, the row's stored quote (applied_quote, saved by /improve-skill-learnings
  when it applied the edit) must exist at merged_sha in a file the record's touched_paths lists, and must not be in
  that file at the record's base_sha (ledger_checks.quote_at_sha). Present -> the learning is applied + merged_sha.
  Missing -> the learning goes back to eligible (status captured), listed in result["returned"]. There is no
  label-based override and no "applied regardless of findings". A learning already applied by the interactive flow
  (status applied, no merged_sha yet) is checked the same way; one with no stored quote cannot be checked and is left
  as it is. Learnings already applied with a merged_sha, or rejected, are skipped, so a second run changes nothing.
  Headless runs never set applied themselves; only this write-back records the merge.
  Age-out: an applied row with applied_at, no merged_sha and no change record naming it, once applied_at is
  config.APPLIED_AGE_OUT_DAYS (7) days old, goes back to captured (update-learning.py clears applied_at; applied_quote is kept so a
  late merge of the apply commit can still verify) and is listed in result["returned"]. Applied rows without applied_at are legacy and are skipped.
  Revert: a change record whose change_id is named by a later record's branch:revert/<change_id> ref (the rule is
  lane_status.reverted_change_ids, not a copy) has its learning rows set to needs-human-review with reason
  REVERT_REASON. Nothing reverts automatically; rows of other changes are untouched; a row already needs-human-review
  or rejected is skipped. A row whose merged_sha is another commit than the record's is left alone, except an apply
  commit listed for that record's merged_sha in config.SQUASH_APPLY_COMMITS (rows repointed off a squash merge).
  Closed-unmerged PR detection is gone with the gh listing: a change record exists only for work that reached main.
  escape_point: per record, commit_escape_point() over the merged_sha diff against its first parent. Exactly one
  markdown section touched in total -> stamped on every learning the record names. Several sections, a non-markdown
  file (e.g. JSON), or an unreadable commit -> left unset. Existing escape_point is never overwritten. The
  clustering model never writes it.
PR url: when the record has a pr:N ref and a target_repo, every update also stores pr_url
  (https://github.com/<target_repo>/pull/<N>) and clears pr_process_close. A direct commit has no PR, so no pr_url.
  The old pr_url backfill and the process-close flagging came from the gh listing and are gone.
When: run by .githooks/post-merge on main after a pull, on the main checkout, after the change-records job has written
  the new records. Updates go through update-learning.py, then learning/learnings-push.py pushes the changed lane files
  (only when something changed).
Test hooks: quote_check(quote, path, sha) -> {"ok": bool, ...} replaces the git-backed quote_at_sha;
  changed_paths(change, learning_id) -> [path] replaces the record-backed file lookup. records is an injectable
  callable returning a list of changes, {"number" (PR number or None), "merge_sha", "base_sha" (optional),
  "ids": [learning ids], "touched_paths": [path]}; load_changes(records_dir) builds them from record files.
  Tests never call GitHub or a model; set LOG_LEARNING_DEST to a temp learnings dir.
Repo for git diffs: writeback(repo=...); the CLI passes --repo or the cwd's git toplevel. Records default to
  <repo>/attribution/change-records (--records-dir overrides).
CLI: lane_writeback.py [--repo PATH] [--records-dir DIR] [--no-push]
"""
import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPDATE_LEARNING = HERE.parent / "learning" / "update-learning.py"


sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

write_change_records = load_module(
    "write_change_records", HERE.parent / "attribution" / "write-change-records.py")

config = load_module("lane_config", HERE / "config.py")
ledger_checks = load_module("ledger_checks_wb", HERE / "ledger_checks.py")
exit_bar = load_module("exit_bar_wb", HERE / "exit_bar.py")
lane_status = load_module("lane_status_wb", HERE / "lane_status.py")

TRAILER_RE = re.compile(r"^Learning-Ids:[ \t]*(.+)$", re.IGNORECASE | re.MULTILINE)
DONE_STATUSES = ("applied", "rejected")
NON_ID_REF_PREFIXES = ("pr:", "branch:")
RECORD_GLOB = "*.json"
REVERT_STATUS = "needs-human-review"
REVERT_REASON = "change reverted"


def trailer_ids(messages):
    """Ordered, de-duplicated learning ids from Learning-Ids trailers across commit messages. Not used by write-back
    itself (it reads ids from change records); kept for lane_benchmark and lane_close_no_penalty, which read PR
    commit messages."""
    seen = []
    for msg in messages:
        for match in TRAILER_RE.finditer(msg or ""):
            for tok in re.split(r"[,\s]+", match.group(1).strip()):
                if tok and tok not in seen:
                    seen.append(tok)
    return seen


def load_changes(records_dir):
    """Lane-learnings change records as changes, oldest merge first. A record that cannot be read is skipped."""
    changes = []
    folder = Path(records_dir)
    for path in sorted(folder.glob(RECORD_GLOB)) if folder.is_dir() else []:
        try:
            rec = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict) or rec.get("lane") != "learnings" or not rec.get("merged_sha"):
            continue
        refs = [ref for ref in rec.get("source_refs") or [] if isinstance(ref, str)]
        number = next((int(ref[3:]) for ref in refs if ref.startswith("pr:") and ref[3:].isdigit()), None)
        repo_slug = rec.get("target_repo")
        url = f"https://github.com/{repo_slug}/pull/{number}" if number and repo_slug else None
        changes.append({"change_id": rec.get("change_id"), "number": number, "url": url, "merge_sha": rec["merged_sha"],
                        "base_sha": rec.get("base_sha") or None,
                        "ids": [ref for ref in refs if not ref.startswith(NON_ID_REF_PREFIXES)],
                        "touched_paths": list(rec.get("touched_paths") or []),
                        "merged_at": rec.get("merged_at") or ""})
    return sorted(changes, key=lambda change: change["merged_at"])


def load_reverted_ids(records_dir):
    """change_ids reverted per lane_status's rule, over every readable record (a revert record is not lane learnings)."""
    folder = Path(records_dir)
    recs = []
    for path in sorted(folder.glob(RECORD_GLOB)) if folder.is_dir() else []:
        try:
            recs.append(json.loads(path.read_text()))
        except (OSError, ValueError):
            continue
    return lane_status.reverted_change_ids(recs)


def _rows_by_id(learnings_dir):
    path = Path(learnings_dir) / "unified-learnings.jsonl"
    if not path.exists():
        return {}
    return {row["id"]: row for row in config.read_jsonl(path) if row.get("id")}


GIT_TIMEOUT = 60


def commit_escape_point(repo, sha):
    """{"path", "section"} when the commit touches exactly one markdown section, else None."""
    git = write_change_records.git
    try:
        names = git(repo, "diff", "--name-only", "--no-renames", "-z", f"{sha}^", sha,
                    check=False, timeout=GIT_TIMEOUT).stdout.split("\0")
        paths = [n for n in names if n]
        if not paths:
            return None
        found = []
        for path in paths:
            if not path.endswith(".md"):
                return None
            sections = write_change_records.derive_sections(repo, f"{sha}^", sha, path,
                                                         timeout=GIT_TIMEOUT)
            if write_change_records.PREAMBLE in sections:
                return None
            found.extend((path, sec) for sec in sections)
    except Exception:
        return None
    if len(found) != 1:
        return None
    return {"path": found[0][0], "section": found[0][1]}


def default_quote_check(repo):
    """check(quote, path, sha, base=None): the quote is in the file at the merge sha and was not there at the PR's
    base commit, so the PR added it. base defaults to the merge sha's first parent; pass the PR base for a rebase
    merge, where the first parent is the previous rebased PR commit, not the base. A file missing at the base (new
    file) counts as not containing it."""
    def check(quote, path, sha, base=None):
        res = ledger_checks.quote_at_sha(quote, path, sha, repo=repo)
        if not res.get("ok"):
            return res
        before = base or f"{sha}^"
        text, err = ledger_checks._git_show(repo, before, path)
        if text is None:
            if "timed out" in err:
                return {"ok": False, "reason": f"cannot read {path} at {before}: {err}"}
            return res
        if ledger_checks.quote_in_text(quote, text)["ok"]:
            return {"ok": False, "reason": f"quote already in {path} before {sha}, not added by it"}
        return res
    return check


def default_changed_paths(repo=None):
    """changed_paths(change, learning_id): the files the change record lists as touched."""
    def paths(change, lid):
        return list(change.get("touched_paths") or [])
    return paths


def merged_verdicts(rows, ids, change, quote_check, changed_paths):
    """{learning_id: (ok, reason)} for ids: the row's stored applied_quote must exist at the merge sha in a file the
    change record lists (default_quote_check also requires it absent before the merge). A learning with no
    stored quote, a quote under config.QUOTE_MIN non-whitespace characters, or no listed file, is a failure."""
    out = {}
    for lid in ids:
        quote = (rows.get(lid) or {}).get("applied_quote")
        if not quote:
            out[lid] = (False, "no applied_quote stored on the learning")
            continue
        if len("".join(str(quote).split())) < config.QUOTE_MIN:
            out[lid] = (False, f"applied_quote shorter than {config.QUOTE_MIN} non-whitespace characters")
            continue
        paths = changed_paths(change, lid)
        if not paths:
            out[lid] = (False, "no file listed by the change record")
            continue
        reasons = []
        for path in paths:
            kw = {"base": change["base_sha"]} if change.get("base_sha") else {}
            res = quote_check(quote, path, change["merge_sha"], **kw)
            if res.get("ok"):
                out[lid] = (True, "ok")
                break
            reasons.append(res.get("reason"))
        else:
            out[lid] = (False, "; ".join(str(reason) for reason in reasons))
    return out


def _is_change_commit(row_sha, merge_sha):
    """True when a row's merged_sha belongs to the change merged at merge_sha: that commit or one of its apply commits."""
    return row_sha == merge_sha or row_sha.startswith(config.SQUASH_APPLY_COMMITS.get(merge_sha, ()))


def _update(args, env):
    return subprocess.run([sys.executable, str(UPDATE_LEARNING), *args], capture_output=True,
                          text=True, env=env, check=False)


def _needs_merge_check(row):
    """A recorded change's learning is checked unless it is already recorded as merged or rejected. A row the interactive
    flow applied (status applied, no merged_sha) is checked too, but only when it stored a quote to check."""
    status = row.get("status")
    if status == "applied" and not row.get("merged_sha"):
        return bool(row.get("applied_quote"))
    return status not in DONE_STATUSES


def _check_key(lid, change):
    """Memo key: the verdict depends on the learning, the merge sha and the base sha the quote is checked against."""
    return f"{lid}@{change['merge_sha']}@{change.get('base_sha') or ''}"


def _failed_checks_path():
    return Path(config.state_dir()) / config.FAILED_CHECKS_FILE


def _load_failed_checks():
    """Set of "<learning id>@<merge sha>" keys whose merge check already failed; empty on a missing or corrupt file."""
    try:
        data = json.loads(_failed_checks_path().read_text())
        return {k for k in data if isinstance(k, str)} if isinstance(data, list) else set()
    except (OSError, ValueError):
        return set()


def _save_failed_checks(keys):
    """Best effort: a write failure only means the pair is re-checked next run."""
    try:
        path = _failed_checks_path()
        config.ensure_private_dir(path.parent)
        config.write_private_atomic(path, json.dumps(sorted(keys)))
    except Exception:
        pass


def _parse_utc(value):
    """datetime for an ISO 8601 UTC string like 2026-11-17T18:30:00Z, None when it is missing or unreadable."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def aged_out_ids(rows, recorded_ids, now):
    """Ids of applied rows to send back to captured: stamped applied_at, no merged_sha, named by no change record,
    and applied_at at least APPLIED_AGE_OUT_DAYS before now. A row without a readable applied_at is legacy: skipped."""
    cutoff = now - timedelta(days=config.APPLIED_AGE_OUT_DAYS)
    out = []
    for lid, row in rows.items():
        if row.get("status") != "applied" or row.get("merged_sha") or lid in recorded_ids:
            continue
        stamped = _parse_utc(row.get("applied_at"))
        if stamped is not None and stamped <= cutoff:
            out.append(lid)
    return out


def writeback(records=None, learnings_dir=None, repo=None, quote_check=None, changed_paths=None, records_dir=None,
              now=None, reverted=None):
    """Verify lane-learnings change records. Returns {"applied": [ids], "rejected": [ids], "errors": [str]}; "rejected"
    is always empty. Added only when non-empty: "returned" (the stored quote missing at the merge sha, or an applied
    row with applied_at and no change record APPLIED_AGE_OUT_DAYS days after it), "reverted" (ids set to
    needs-human-review). now (UTC datetime) and reverted (set of reverted change_ids, default read from the records
    folder) are test hooks."""
    if learnings_dir is None:
        learnings_dir = os.environ.get("LOG_LEARNING_DEST") or str(config.UNIFIED.parent)
    env = dict(os.environ, LOG_LEARNING_DEST=str(learnings_dir))
    quote_check = quote_check or default_quote_check(repo)
    changed_paths = changed_paths or default_changed_paths(repo)
    folder = None
    if records is None:
        folder = Path(records_dir) if records_dir else (Path(repo) / "attribution" / "change-records" if repo
                                 else write_change_records.change_records_path())
        records = lambda: load_changes(folder)  # noqa: E731
    if reverted is None:
        reverted = load_reverted_ids(folder) if folder is not None else set()
    rows = _rows_by_id(learnings_dir)
    statuses = {i: r.get("status") for i, r in rows.items()}
    result = {"applied": [], "rejected": [], "errors": []}
    checked_merges = set()
    failed_checks = _load_failed_checks()
    failed_before = set(failed_checks)
    changes = list(records())
    for change in changes:
        if change["merge_sha"] in checked_merges:
            continue  # already checked at this merge sha in this run
        checked_merges.add(change["merge_sha"])
        if change.get("change_id") and change["change_id"] in reverted:
            continue  # handled by the revert pass below
        todo = [lid for lid in dict.fromkeys(change.get("ids") or []) if lid in rows
                and _needs_merge_check(rows[lid]) and _check_key(lid, change) not in failed_checks]
        if not todo:
            continue
        escape = None
        if repo and any(not rows[lid].get("escape_point") for lid in todo):
            escape = commit_escape_point(repo, change["merge_sha"])
        # Explicit on every outcome, so a process-close flag left from an earlier PR never carries onto this one.
        pr_url_args = ["--pr-url", change["url"], "--no-process-close"] if change.get("url") else []
        verdicts = merged_verdicts(rows, todo, change, quote_check, changed_paths)
        exit_bar.record(change.get("number") or change["merge_sha"][:12], all(ok for ok, _ in verdicts.values()))
        for lid in todo:
            ok, why = verdicts[lid]
            if not ok:
                failed_checks.add(_check_key(lid, change))
                if statuses[lid] != "captured":
                    proc = _update(["--id", lid, "--status", "captured", *pr_url_args], env)
                    if proc.returncode != 0:
                        result["errors"].append(f"{lid}: {proc.stderr.strip()}")
                        continue
                    statuses[lid] = "captured"
                result.setdefault("returned", []).append(lid)
                continue
            args = ["--id", lid, "--status", "applied", "--merged-sha", change["merge_sha"], *pr_url_args]
            if escape and not rows[lid].get("escape_point"):
                args += ["--escape-point", json.dumps(escape)]
            proc = _update(args, env)
            if proc.returncode != 0:
                result["errors"].append(f"{lid}: {proc.stderr.strip()}")
                continue
            statuses[lid] = "applied"
            rows[lid] = dict(rows[lid], status="applied", merged_sha=change["merge_sha"])
            result["applied"].append(lid)
    if folder is not None and not (folder.is_dir() and os.access(folder, os.R_OK | os.X_OK)):
        # Records folder absent or unreadable: an empty change list is not evidence, so age-out and revert must not run.
        if failed_checks != failed_before:
            _save_failed_checks(failed_checks)
        return result
    # Ids named by a non-reverted change at each position (changes are oldest merge first): a revert must not undo a
    # row that a later change re-applied.
    later_ids = [set() for _ in changes]
    seen_later = set()
    for pos in range(len(changes) - 1, -1, -1):
        later_ids[pos] = set(seen_later)
        change = changes[pos]
        if not (change.get("change_id") and change["change_id"] in reverted):
            seen_later.update(change.get("ids") or [])
    for pos, change in enumerate(changes):
        if not (change.get("change_id") and change["change_id"] in reverted):
            continue
        for lid in dict.fromkeys(change.get("ids") or []):
            if lid not in rows or rows[lid].get("status") in (REVERT_STATUS, "rejected"):
                continue
            if lid in later_ids[pos]:
                continue  # a later change re-applied this row
            merged = rows[lid].get("merged_sha")
            if merged and not _is_change_commit(merged, change["merge_sha"]):
                continue  # the row's merge is not the reverted one
            proc = _update(["--id", lid, "--status", REVERT_STATUS, "--reason", REVERT_REASON], env)
            if proc.returncode != 0:
                result["errors"].append(f"{lid}: {proc.stderr.strip()}")
                continue
            rows[lid] = dict(rows[lid], status=REVERT_STATUS)
            statuses[lid] = REVERT_STATUS
            result.setdefault("reverted", []).append(lid)
    recorded_ids = {lid for change in changes for lid in change.get("ids") or []}
    for lid in aged_out_ids(rows, recorded_ids, now or datetime.now(timezone.utc)):
        if lid in result.get("returned", []):
            continue
        # Keep applied_quote: the apply commit may sit in a PR open past the age-out window, and a late merge must
        # still be able to verify against the stored quote.
        quote = rows[lid].get("applied_quote")
        args = ["--id", lid, "--status", "captured"] + (["--applied-quote", quote] if quote else [])
        proc = _update(args, env)
        if proc.returncode != 0:
            result["errors"].append(f"{lid}: {proc.stderr.strip()}")
            continue
        statuses[lid] = "captured"
        result.setdefault("returned", []).append(lid)
    if failed_checks != failed_before:
        _save_failed_checks(failed_checks)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=None, help="main checkout (default: git toplevel of cwd)")
    ap.add_argument("--records-dir", default=None,
                    help="change records folder (default: <repo>/attribution/change-records)")
    ap.add_argument("--no-push", action="store_true")
    args = ap.parse_args(argv)
    repo = args.repo or subprocess.run(["git", "rev-parse", "--show-toplevel"],
                                       capture_output=True, text=True).stdout.strip()
    res = writeback(repo=repo, records_dir=args.records_dir)
    print(json.dumps(res))
    for e in res["errors"]:
        print(f"warning: {e}", file=sys.stderr)
    if (res["applied"] or res.get("returned") or res.get("reverted")) and not args.no_push:
        push = load_module("learnings_push", HERE.parent / "learning" / "learnings-push.py")
        print(push.push_learnings(repo)["message"])
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
