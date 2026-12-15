#!/usr/bin/env python3
"""fix_commit_recovery.py: find the commit that applied an old learning, for the before/after admission check.

What: for a learning applied before fix tracing existed (no merged_sha), recover the fixing commit from git.
  - Source "applied_quote": `git log -S<applied_quote>` over the skill's files; the oldest commit that added it.
  - Source "fix text": no applied_quote (true of every row today). Take distinctive lines from row["fix"] (each
    non-empty line, each sentence, each `backticked` span, 15+ chars) and look for one in the added lines of the
    commits that touch the skill's files after the row's timestamp; the oldest such commit wins.
  - Source "none": no match; the row is left out of benchmarking.
  recover(row, repo, skill_paths=None) -> {"commit": sha|None, "source": "applied_quote"|"fix text"|"none"}.
  skill_paths defaults to claude-code-shared/skills/<row["improves"]>.
  summarize(rows, repo) -> {skill: {"matched", "unmatched", "sources": {source: n}}} so the 10-case bar can be
  judged early. admission_gate.refs_for reads the result from row["recovered_sha"].
CLI: fix_commit_recovery.py <learnings.jsonl> [--skill NAME ...] [--repo DIR]   prints counts per skill.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

MIN_LINE = 15


def _git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def default_paths(row):
    return [f"claude-code-shared/skills/{row.get('improves')}"]


def _norm(s):
    return re.sub(r"\s+", " ", s).strip(" .;:").lower()


def fix_lines(fix):
    """Distinctive candidate lines from a fix text, longest first."""
    out = set()
    for ln in str(fix or "").splitlines():
        ln = ln.strip()
        out.add(ln)
        out.update(re.split(r"(?<=[.;:])\s+", ln))
        out.update(re.findall(r"`([^`]+)`", ln))
    norm = {_norm(c) for c in out}
    return sorted((c for c in norm if len(c) >= MIN_LINE), key=len, reverse=True)


def _by_quote(row, repo, paths):
    shas = _git(repo, "log", "-S" + row["applied_quote"], "--reverse", "--format=%H", "--", *paths).split()
    return shas[0] if shas else None


def _by_fix_text(row, repo, paths):
    cands = fix_lines(row.get("fix"))
    if not cands:
        return None
    args = ["log", "--reverse", "--format=%H"]
    if row.get("timestamp"):
        args.append("--after=" + row["timestamp"])
    for sha in _git(repo, *args, "--", *paths).split():
        diff = _git(repo, "show", "-U0", "--format=", sha, "--", *paths)
        added = [_norm(ln[1:]) for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
        if any(c in a for c in cands for a in added):
            return sha
    return None


def recover(row, repo, skill_paths=None):
    paths = skill_paths or default_paths(row)
    if row.get("applied_quote"):
        sha = _by_quote(row, repo, paths)
        if sha:
            return {"commit": sha, "source": "applied_quote"}
    sha = _by_fix_text(row, repo, paths)
    if sha:
        return {"commit": sha, "source": "fix text"}
    return {"commit": None, "source": "none"}


def summarize(rows, repo):
    out = {}
    for row in rows:
        s = out.setdefault(row.get("improves") or "?", {"matched": 0, "unmatched": 0, "sources": {}})
        src = recover(row, repo)["source"]
        s["sources"][src] = s["sources"].get(src, 0) + 1
        s["matched" if src != "none" else "unmatched"] += 1
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("learnings")
    ap.add_argument("--skill", action="append")
    ap.add_argument("--repo", default=str(Path(__file__).resolve().parents[3]))
    a = ap.parse_args(argv)
    rows = [json.loads(l) for l in Path(a.learnings).read_text().splitlines() if l.strip()]
    rows = [r for r in rows if r.get("improves_type") == "skill" and (not a.skill or r.get("improves") in a.skill)]
    for skill, s in sorted(summarize(rows, a.repo).items()):
        print(f"{skill}: matched={s['matched']} unmatched={s['unmatched']} sources={json.dumps(s['sources'], sort_keys=True)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
