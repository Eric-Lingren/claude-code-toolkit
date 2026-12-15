#!/usr/bin/env python3
"""branch-to-seed.py - resolve a PR branch to the seed (and tasks file) that produced it.

What: scans docs/tasks/*.json, then the docs/archive/*.json bundles, for a tasks file whose
      branching.branch (single strategy) or any task.branch (per-task strategy) equals the branch.
      Tasks files with source.type "seed" and a source.ref name the seed; the seed path is
      docs/seeds/<ref>. A ref or tasks file name that is not a bare *.json file name is ignored.
      When several tasks files share a branch, the newest (by file name) wins.
When: called by pr-code-review and pr-revise before they spawn attribution-tracer, so the tracer
      gets seed_path and tasks_path instead of dead-ending on a session-sourced task file.

Usage: branch-to-seed.py <branch> [--root DIR]

  <branch>      branch name; a leading "origin/" or "refs/heads/" is ignored
  --root DIR    project root holding docs/ (default: git toplevel of the cwd, else the cwd)

Exit codes:
  0  found; stdout is one JSON line {"branch", "seed_path", "tasks_path"} (paths relative to root)
  1  no seed found for the branch (stderr says so); not an error for the caller, omit the paths
  2  usage error
"""

import argparse
import json
import pathlib
import re
import subprocess
import sys


def _strip_prefix(branch):
    for prefix in ("refs/heads/", "refs/remotes/origin/", "origin/"):
        if branch.startswith(prefix):
            return branch[len(prefix):]
    return branch


_SAFE_NAME = re.compile(r"[A-Za-z0-9._-]+\.json")


def _safe_name(name):
    """True only for a bare *.json file name: no separators, no '..' component."""
    return isinstance(name, str) and ".." not in name and _SAFE_NAME.fullmatch(name) is not None


def _branches(doc):
    out = set()
    branching = doc.get("branching")
    if isinstance(branching, dict) and branching.get("branch"):
        out.add(branching["branch"])
    for task in doc.get("tasks") or []:
        if isinstance(task, dict) and task.get("branch"):
            out.add(task["branch"])
    return out


def _seed_ref(doc):
    source = doc.get("source")
    if isinstance(source, dict) and source.get("type") == "seed" and source.get("ref"):
        return source["ref"]
    return None


def _candidates(root):
    """Yield (basename, tasks_doc) for active tasks files, then archived ones."""
    for path in sorted((root / "docs" / "tasks").glob("*.json")):
        try:
            doc = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict):
            yield path.name, doc
    for bundle_path in sorted((root / "docs" / "archive").glob("*.json")):
        try:
            bundle = json.loads(bundle_path.read_text())
        except (OSError, ValueError):
            continue
        for artifact in (bundle.get("artifacts") or []) if isinstance(bundle, dict) else []:
            content = artifact.get("content") if isinstance(artifact, dict) else None
            if isinstance(content, dict) and isinstance(content.get("tasks"), list):
                yield artifact.get("filename", ""), content


def lookup(root, branch):
    matches = {}
    for name, doc in _candidates(root):
        ref = _seed_ref(doc)
        if ref and _safe_name(ref) and _safe_name(name) and branch in _branches(doc):
            matches[name] = ref
    if not matches:
        return None
    name = max(matches)
    return {
        "branch": branch,
        "seed_path": f"docs/seeds/{matches[name]}",
        "tasks_path": f"docs/tasks/{name}",
    }


def _default_root():
    try:
        top = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True
        ).stdout.strip()
        return pathlib.Path(top)
    except (OSError, subprocess.CalledProcessError):
        return pathlib.Path.cwd()


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="branch-to-seed.py",
        description="Resolve a PR branch to its seed and tasks file. Exit 1 when the branch has no seed.",
    )
    parser.add_argument("branch", nargs="?", help="branch name to resolve")
    parser.add_argument("--root", help="project root containing docs/ (default: git toplevel or cwd)")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2

    branch = _strip_prefix((args.branch or "").strip())
    if not branch:
        print("usage: branch-to-seed.py <branch> [--root DIR]", file=sys.stderr)
        return 2

    root = pathlib.Path(args.root) if args.root else _default_root()
    found = lookup(root, branch)
    if found is None:
        print(f"no seed found for branch '{branch}'", file=sys.stderr)
        return 1
    print(json.dumps(found))
    return 0


if __name__ == "__main__":
    sys.exit(main())
