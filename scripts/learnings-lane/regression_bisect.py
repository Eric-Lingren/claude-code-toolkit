#!/usr/bin/env python3
"""regression_bisect.py: name the first commit that broke each failing case of a skill's regression suite.

Usage: regression_bisect.py SKILL --good SHA --cases NAME[,NAME...] --runner CMD [--repo DIR] [--head REV] [--paths PATH[,PATH...]]

What:
  Commits. Every non-merge commit after --good up to --head (default HEAD), oldest first. --paths (comma-separated)
    keeps only commits touching those paths (the skill's files); a commit outside them cannot break the skill.
  Search. Binary search, assuming a case that fails at a commit keeps failing after it. One probe at the newest commit
    drops cases that do not fail there (not reproduced); the rest are bisected together, each probe running only the
    cases still unresolved in that half. Cost is 1 + O(log n) runner calls, not one per commit.
  Runner. CMD is called as `CMD SHA NAME...` and prints the names that FAILED at SHA, one per line. The caller supplies
    it (it checks out SHA and runs the named cases through the benchmark); this module starts no model.
  Alert. alert_text() names the culprit commit per case; a case that never fails in the range is reported as not
    reproduced. A runner that exits non-zero aborts with its stderr and exit 2 (never reads as 'not reproduced').
Tests: scripts/tests/test_regression_bisect.py.
"""
import argparse
import subprocess
import sys


class RunnerError(RuntimeError):
    """The runner command exited non-zero; its output cannot be trusted."""


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


def commits_since(repo, good, head="HEAD", paths=()):
    """[(sha, subject)] after good up to head, oldest first; only commits touching paths when given."""
    cmd = ["log", "--no-merges", "--reverse", "--format=%H %s", f"{good}..{head}"]
    if paths:
        cmd += ["--", *paths]
    out = git(repo, *cmd)
    return [tuple(line.split(" ", 1)) if " " in line else (line, "") for line in out.splitlines() if line]


def pinpoint(commit_list, failing, runner):
    """{case: (sha, subject) or None}. runner(sha, [cases]) -> set of cases that failed at sha.

    Head probe, then bisect: a case failing at commit i is blamed on the oldest commit where it fails."""
    blame = {c: None for c in failing}
    if not commit_list or not failing:
        return blame

    def failed_at(i, cases):
        return set(runner(commit_list[i][0], list(cases))) & set(cases)

    def solve(lo, hi, cases):
        # every case in `cases` fails at hi and (if lo > 0) passes at lo - 1; first bad is in [lo, hi]
        while lo < hi and cases:
            mid = (lo + hi) // 2
            bad = failed_at(mid, cases)
            good = [c for c in cases if c not in bad]
            if good:
                solve(mid + 1, hi, good)
            cases, hi = [c for c in cases if c in bad], mid
        for c in cases:
            blame[c] = commit_list[lo]

    last = len(commit_list) - 1
    broken = failed_at(last, failing)
    solve(0, last, [c for c in failing if c in broken])
    return blame


def alert_text(skill, blame):
    lines = [f"regression suite for {skill} failed: {len(blame)} case(s)"]
    for case, hit in blame.items():
        if hit:
            lines.append(f"  {case}: first broken by {hit[0][:10]} {hit[1]}")
        else:
            lines.append(f"  {case}: no commit in range reproduces the failure")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("skill")
    ap.add_argument("--good", required=True)
    ap.add_argument("--cases", required=True)
    ap.add_argument("--runner", required=True)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--paths", default="", help="comma-separated paths; only commits touching them are searched")
    a = ap.parse_args(argv)

    def runner(sha, names):
        p = subprocess.run([a.runner, sha, *names], cwd=a.repo, capture_output=True, text=True)
        if p.returncode != 0:
            raise RunnerError(f"runner exited {p.returncode} at {sha[:10]}: {p.stderr.strip()}")
        return {line.strip() for line in p.stdout.splitlines() if line.strip()}

    cases = [c for c in a.cases.split(",") if c]
    try:
        blame = pinpoint(commits_since(a.repo, a.good, a.head, [p for p in a.paths.split(',') if p]), cases, runner)
    except RunnerError as e:
        print(f"regression_bisect: {e}", file=sys.stderr)
        return 2
    print(alert_text(a.skill, blame))
    return 0


if __name__ == "__main__":
    sys.exit(main())
