#!/usr/bin/env python3
"""admission_gate.py: fail-before / pass-after check run before a new regression case is admitted to an eval.

What: admit(case, row, runner) runs the case on the skill before the fix and after it.
  - Refs: row["merged_sha"] (the commit where the lane applied the fix), else row["recovered_sha"] (found by
    fix_commit_recovery.py for an old row) -> before "<commit>^", after "<commit>". A row
    with no fixing commit (stale row) is checked against its own recorded state: before is row["dotfiles_sha"] (the
    repo state when the mistake happened), or row["dotfiles_base_sha"] (the commit shared with main) when the
    dotfiles_sha commit is no longer in the repo (rebase merge and cleanup); after is CURRENT_REF (the skill as it is
    now). With no fixing commit and neither recorded commit in the repo (or neither field set), the verdict is
    "unverifiable" (rejected).
  - Commit existence: exists(sha) -> bool, taken by admit, refs_for, verifiable, group_verifiable, pick_member and
    is_open_candidate. Default commit_exists, which asks git in the checkout holding this script. Only recorded-state
    commits are looked up; merged_sha and recovered_sha are used as they are.
  - runner(case, ref) -> True when the skill's output passes the case at that ref. Injected; tests stub it.
  - Order: the before run goes first. When it passes the case stops as "redraft" and the after run is never made
    (after is None). Only a failing before run is followed by the after run.
  - Verdicts: "admitted" (fails before, passes after: a regression case); "redraft" (passes before: guards nothing,
    sent back to be redrafted); "open" (row has no fix yet, status captured or stale, and the case fails at the recorded
    state and still fails at HEAD: a known failure the skill has not fixed; admitted is False so it stays out of the
    regression count, and it becomes a regression case once a fix lands and the case passes after);
    "rejected" (fails both times, with a fix or a row that cannot be open); "unverifiable" (no refs).
  - Group check: group_verifiable(rows) is true when any member is verifiable; pick_member(rows) returns the newest
    verifiable member, the one the case is built from.
  Returns {"admitted": bool, "verdict", "case_type", "before", "after", "before_ref", "after_ref", "reason"}.
  case_type is "regression" for admitted, "open" for open, else None.
CLI: none.
"""

import subprocess
from pathlib import Path

# The checkout holding this script: where recorded commits are looked up (case_runner.py's default --repo).
REPO = Path(__file__).resolve().parents[3]

# The "after" ref for a stale row: the skill as it is now.
CURRENT_REF = "HEAD"


def commit_exists(sha, repo=REPO):
    """True when sha names a commit in repo."""
    proc = subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=repo, capture_output=True)
    return proc.returncode == 0


def recorded_state(row, exists=None):
    """The row's recorded commit that is still in the repo (dotfiles_sha, else dotfiles_base_sha), or None."""
    exists = exists or commit_exists
    for field in ("dotfiles_sha", "dotfiles_base_sha"):
        sha = row.get(field)
        if sha and exists(sha):
            return sha
    return None


def refs_for(row, exists=None):
    """(before_ref, after_ref) for a row, or (None, None) when it has no fixing commit and no recorded state."""
    row = row or {}
    commit = row.get("merged_sha") or row.get("recovered_sha")
    if commit:
        return f"{commit}^", commit
    before = recorded_state(row, exists)
    return (before, CURRENT_REF) if before else (None, None)


def verifiable(row, exists=None):
    """True when the row has a fix commit or a recorded state to check a case against. Cheap; no model call."""
    return refs_for(row, exists)[0] is not None


# Statuses of a row that has no fix yet and may be admitted as an open case.
OPEN_STATUSES = ("captured", "stale")


def has_fix_commit(row):
    row = row or {}
    return bool(row.get("merged_sha") or row.get("recovered_sha"))


def group_verifiable(members, exists=None):
    """True when any member row has a fix commit or a recorded state."""
    return any(verifiable(r, exists) for r in members)


def pick_member(members, exists=None):
    """Newest verifiable member (latest timestamp; ties go to the later row), or None. The case is built from it."""
    ok = [(n, r) for n, r in enumerate(members) if verifiable(r, exists)]
    if not ok:
        return None
    return max(ok, key=lambda nr: (str(nr[1].get("timestamp") or ""), nr[0]))[1]


def is_open_candidate(row, exists=None):
    """No fix yet (no fix commit), status captured or stale, and a recorded state to run at."""
    row = row or {}
    return not has_fix_commit(row) and row.get("status") in OPEN_STATUSES and recorded_state(row, exists) is not None


def admit(case, row, runner, exists=None):
    before_ref, after_ref = refs_for(row, exists)
    if not before_ref:
        return {"admitted": False, "verdict": "unverifiable", "case_type": None, "before": None, "after": None,
                "before_ref": None, "after_ref": None, "reason": "no fixing commit and no recorded state to check against"}
    before = bool(runner(case, before_ref))
    if before:
        # Cheap check first: already passing before the fix guards nothing; the after run is never made.
        return {"admitted": False, "verdict": "redraft", "case_type": None, "before": True, "after": None, "before_ref": before_ref,
                "after_ref": after_ref, "reason": "passes before the fix; it guards nothing, redraft it"}
    after = bool(runner(case, after_ref))
    out = {"before": before, "after": after, "before_ref": before_ref, "after_ref": after_ref}
    if after:
        return dict(out, admitted=True, verdict="admitted", case_type="regression", reason="fails before the fix, passes after")
    if is_open_candidate(row, exists):
        return dict(out, admitted=False, verdict="open", case_type="open",
                    reason="fails at the recorded state and still fails at HEAD; a known failure the skill has not fixed")
    return dict(out, admitted=False, verdict="rejected", case_type=None, reason="fails after the fix; the case is wrong or the fix does not hold")
