#!/usr/bin/env python3
"""repoint_pr161.py: one-time repoint of the PR 161 learning rows from the squash commit to their apply commits.

What: PR 161 was squash merged, so its rows carry the squash sha as merged_sha. Each apply commit behind the squash names
  its rows in a Learning-Ids trailer. The commits are fetched from refs/pull/161/head (kept after the branch is deleted)
  and every row whose merged_sha is the squash sha gets the full sha of the commit that names it. A named row without
  the squash sha is left alone.
Default is a dry run: prints the mapping and changes no row and no tag.
--write creates one local tag per apply commit (learnings-apply/pr-161/<sha8>), then sets merged_sha through
  update-learning.py (never edits rows by hand; env LOG_LEARNING_DEST points it at the directory of the learnings file).
It never pushes: it prints the git push command for the tags. Safe to rerun.
Stops before any tag or write (exit 1) when an apply commit is missing, a row on the squash sha is named by no commit or
  by two, the row count (to move plus already moved) is not the expected 18, or a tag name points at another commit.
An update-learning.py failure during --write also exits 1: tags exist and some rows may have moved, and a re-run with
  --write finishes the job once the cause it printed is fixed.
CLI: repoint_pr161.py [<unified-learnings.jsonl>] [--repo DIR] [--write]
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

LANE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(LANE_DIR))
from backfill_fix_shas import TRAILER_RE, UPDATE, _git  # noqa: E402
from lane_loader import load_module  # noqa: E402

config = load_module("lane_config_repoint", LANE_DIR / "config.py")
SQUASH_SHA = config.PR161_SQUASH_SHA
APPLY_COMMITS = config.PR161_APPLY_COMMITS
EXPECTED_ROWS = 18
PR_REF = "refs/pull/161/head"
TAG_PREFIX = "learnings-apply/pr-161/"


def named_ids(sha, repo):
    """Row ids named by the Learning-Ids trailer of one commit."""
    body = _git(repo, "log", "-1", "--format=%B", sha)
    return [i for m in TRAILER_RE.finditer(body) for i in m.group(1).replace(",", " ").split()]


class Stop(Exception):
    """A precondition failed: nothing has been tagged or written."""


class WriteFailed(Exception):
    """update-learning.py failed after tagging: some rows may already have moved."""


def resolve_commits(repo):
    shas = []
    for short in APPLY_COMMITS:
        sha = _git(repo, "rev-parse", "--verify", "-q", short + "^{commit}").strip()
        if not sha:
            raise Stop(f"apply commit {short} not found (is {PR_REF} fetched?)")
        shas.append(sha)
    return shas


def plan(rows, shas, repo):
    """{full apply sha: [row ids still on the squash sha that its trailer names]}.

    The expected count covers rows still on the squash sha plus rows already on the commit that names them, so a rerun
    (or a run after a partial write) passes and any other state stops.
    """
    merged = {r.get("id"): r.get("merged_sha") for r in rows}
    mapping, seen, done = {}, set(), 0
    named = [named_ids(sha, repo) for sha in shas]
    flat = [i for ids in named for i in set(ids)]
    for sha, ids in zip(shas, named):
        twice = sorted({i for i in ids if flat.count(i) > 1 and merged.get(i) in (SQUASH_SHA, *shas)})
        if twice:
            raise Stop(f"row named by more than one apply commit: {', '.join(twice)}")
        mapping[sha] = [i for i in dict.fromkeys(ids) if merged.get(i) == SQUASH_SHA]
        seen.update(mapping[sha])
        done += sum(1 for i in set(ids) if merged.get(i) == sha)
    unnamed = sorted(i for i, m in merged.items() if m == SQUASH_SHA and i not in seen)
    if unnamed:
        raise Stop(f"row on the squash sha named by no apply commit: {', '.join(unnamed)}")
    if len(seen) + done != EXPECTED_ROWS:
        raise Stop(f"expected {EXPECTED_ROWS} rows, found {len(seen) + done} ({len(seen)} to move, {done} already moved)")
    return mapping


def tag_commits(shas, repo):
    """Create the missing lightweight tags; returns every tag name. All names are checked before the first is made."""
    names, missing = [], []
    for sha in shas:
        name = TAG_PREFIX + sha[:8]
        names.append(name)
        at = _git(repo, "rev-parse", "--verify", "-q", f"refs/tags/{name}^{{commit}}").strip()
        if not at:
            missing.append((name, sha))
        elif at != sha:
            raise Stop(f"tag {name} already points elsewhere")
    for name, sha in missing:
        subprocess.run(["git", "-C", str(repo), "tag", "--no-sign", name, sha], check=True)
    return names


def write_rows(mapping, learnings):
    """One update-learning.py call per apply commit; its failure stops the script."""
    env = {**os.environ, "LOG_LEARNING_DEST": str(Path(learnings).resolve().parent)}
    for sha, ids in mapping.items():
        if not ids:
            continue
        cmd = [sys.executable, str(UPDATE), "--merged-sha", sha]
        for row_id in ids:
            cmd += ["--id", row_id]
        try:
            subprocess.run(cmd, check=True, env=env)
        except subprocess.CalledProcessError as e:
            raise WriteFailed(f"update-learning.py failed (exit {e.returncode}); the tags exist and some rows may "
                              "have moved. Fix the cause shown above, then re-run with --write to finish the job.") from e


def run(learnings, repo, write):
    # update-learning.py only rewrites a file of this name; another name would read one file and write a different one
    if Path(learnings).name != "unified-learnings.jsonl":
        raise Stop("the learnings file must be named unified-learnings.jsonl")
    rows = [json.loads(l) for l in Path(learnings).read_text().splitlines() if l.strip()]
    if subprocess.run(["git", "-C", str(repo), "fetch", "origin", PR_REF], capture_output=True).returncode != 0:
        print(f"WARNING: could not fetch {PR_REF}; using the commits already present", file=sys.stderr)
    shas = resolve_commits(repo)
    mapping = plan(rows, shas, repo)
    for sha, ids in mapping.items():
        print(f"{sha[:8]}: {len(ids)} row(s)")
        for row_id in ids:
            print(f"  {row_id} -> {sha}")
    print(f"total to move: {sum(map(len, mapping.values()))}")
    if not write:
        print("mode: dry run (nothing written)")
        return
    names = tag_commits(shas, repo)
    write_rows(mapping, learnings)
    print("mode: write")
    print("push the tags yourself:")
    print(f"  git -C {shlex.quote(str(repo))} push origin " + " ".join("refs/tags/" + n for n in names))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("learnings", nargs="?", default=str(LANE_DIR.parents[1] / "learnings" / "unified-learnings.jsonl"))
    ap.add_argument("--repo", default=str(LANE_DIR.parents[2]))
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args(argv)
    try:
        run(a.learnings, a.repo, a.write)
    except (Stop, WriteFailed) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
