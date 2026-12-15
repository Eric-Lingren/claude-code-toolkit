"""Test support for lane_writeback: stub the git-backed merged-sha quote check and the file lookup. Nothing here
touches the real learnings file or the real lane state dir: conftest points LANE_STATE_DIR at a per-test tmp path.

A learning row stores the quote of the text its apply added (applied_quote); write-back checks that quote at the
merged sha in the files the learning's commit changed. Tests give rows applied_quote=QUOTE and arm the two hooks."""

FILE = "skills/x/SKILL.md"
QUOTE = "NEW LINE ADDED BY THE EDIT"


def quotes_present(monkeypatch, wb, missing=(), files=None):
    """Replace the git-backed checks: the quote is present at the merged sha except in `missing` file paths, and every
    learning's commit changed `files` (default [FILE]). Returns the quote-check call log."""
    calls = []
    changed = list(files or [FILE])

    def check(quote, path, sha):
        calls.append((quote, path, sha))
        return {"ok": path not in missing, "reason": f"quote not found in {path} at {sha}"}
    monkeypatch.setattr(wb, "default_quote_check", lambda repo: check)
    monkeypatch.setattr(wb, "default_changed_paths", lambda repo: lambda pr, lid: list(changed))
    return calls


def change(ids=("L1", "L2"), sha="abc123def456", **extra):
    """One lane-learnings change record as write-back sees it (see lane_writeback.load_changes)."""
    return {"number": 7, "merge_sha": sha, "base_sha": None, "ids": list(ids), "touched_paths": [FILE], **extra}


def arm(monkeypatch, wb):
    """Always-present quote check, one changed file per learning. Returns the quote-check call log."""
    return quotes_present(monkeypatch, wb)
