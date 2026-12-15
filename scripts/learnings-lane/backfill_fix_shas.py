#!/usr/bin/env python3
"""backfill_fix_shas.py: fill merged_sha and applied_quote on skill learnings that were applied before those fields existed.

What: for each learning with status applied and no merged_sha, find the commit whose message carries a Learning-Ids
  trailer naming the row id (git log --grep, then the trailer is parsed so an id inside other text never matches);
  the oldest such commit wins and its sha becomes merged_sha. applied_quote is the longest added line (trimmed, cut at
  120 characters) of that commit's diff on the skill's files, taken only when it occurs in the file at that commit;
  a row whose commit has no such line gets merged_sha alone.
Source per row: "trailer" (a commit was found) or "none" (unmatched, row left alone).
Default is a dry run: prints matched, unmatched and source counts per skill, plus one line per match.
--write sets the fields through update-learning.py (never edits rows by hand; env LOG_LEARNING_DEST points it at the
  directory of the learnings file). Without --write nothing is written.
CLI: backfill_fix_shas.py <learnings.jsonl> [--skill NAME ...] [--repo DIR] [--write]
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

QUOTE_MAX = 120
TRAILER_RE = re.compile(r"^Learning-Ids:[ \t]*(.+)$", re.IGNORECASE | re.MULTILINE)
UPDATE = Path(__file__).resolve().parents[1] / "learning" / "update-learning.py"


def _git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def skill_paths(row):
    return [f"claude-code-shared/skills/{row.get('improves')}"]


def find_commit(row_id, repo):
    """Oldest commit whose Learning-Ids trailer names row_id, or None."""
    out = _git(repo, "log", "--reverse", "--fixed-strings", "--grep=" + row_id, "--format=%H%x1f%B%x1e")
    for rec in out.split("\x1e"):
        sha, _, body = rec.strip().partition("\x1f")
        for m in TRAILER_RE.finditer(body):
            if row_id in re.split(r"[,\s]+", m.group(1).strip()):
                return sha
    return None


def pick_quote(sha, paths, repo):
    """Longest added line of the commit's diff on paths (trimmed, cut at 120) that occurs in that file at the commit."""
    files = _git(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha, "--", *paths).split("\n")
    best = None
    for path in (f for f in files if f):
        content = _git(repo, "show", f"{sha}:{path}")
        diff = _git(repo, "show", "-U0", "--format=", sha, "--", path)
        for ln in diff.splitlines():
            if not ln.startswith("+") or ln.startswith("+++"):
                continue
            cand = ln[1:].strip()[:QUOTE_MAX].rstrip()
            if cand and cand in content and (best is None or len(cand) > len(best)):
                best = cand
    return best


def backfill_row(row, repo):
    sha = find_commit(row["id"], repo)
    if not sha:
        return {"commit": None, "quote": None, "source": "none"}
    return {"commit": sha, "quote": pick_quote(sha, skill_paths(row), repo), "source": "trailer"}


def candidates(rows):
    return [r for r in rows if r.get("status") == "applied" and not r.get("merged_sha")
            and r.get("improves_type") == "skill"]


def write_row(row, found, learnings):
    cmd = [sys.executable, str(UPDATE), "--id", row["id"], "--merged-sha", found["commit"]]
    if found["quote"]:
        cmd += ["--applied-quote", found["quote"]]
    env = {**os.environ, "LOG_LEARNING_DEST": str(Path(learnings).resolve().parent)}
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        print(f"ERROR {row['id']}: {r.stderr.strip()}", file=sys.stderr)
    return r.returncode == 0


def run(rows, repo, learnings, write=False):
    """({skill: {"matched", "unmatched", "sources", "written"}}, [(row, found)])."""
    summary, results = {}, []
    for row in candidates(rows):
        s = summary.setdefault(row.get("improves") or "?", {"matched": 0, "unmatched": 0, "sources": {}, "written": 0})
        found = backfill_row(row, repo)
        s["sources"][found["source"]] = s["sources"].get(found["source"], 0) + 1
        s["matched" if found["commit"] else "unmatched"] += 1
        results.append((row, found))
        if write and found["commit"] and write_row(row, found, learnings):
            s["written"] += 1
    return summary, results


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("learnings")
    ap.add_argument("--skill", action="append")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[3]))
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    rows = [json.loads(l) for l in Path(a.learnings).read_text().splitlines() if l.strip()]
    if a.skill:
        rows = [r for r in rows if r.get("improves") in a.skill]
    summary, results = run(rows, a.repo, a.learnings, a.write)
    for skill, s in sorted(summary.items()):
        print(f"{skill}: matched={s['matched']} unmatched={s['unmatched']} sources={json.dumps(s['sources'], sort_keys=True)}"
              + (f" written={s['written']}" if a.write else ""))
    for row, found in results:
        if found["commit"]:
            print(f"  {row['improves']} {row['id']} {found['commit'][:10]} quote={found['quote']!r}")
    print("mode: " + ("write" if a.write else "dry run (nothing written)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
