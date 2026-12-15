#!/usr/bin/env python3
"""destination.py - resolve the ticket system for a repo.

  destination.py [--repo Org/Repo] [--policy F] [--routing F]

Reads the repo's `domain` from repo-policy.json, then the domain's code
destination in task-routing.json. Prints JSON {repo, domain, adapter} where
adapter is `linear` or `github-issues`. Without --repo the repo comes from
`git remote get-url origin` in the current directory.

Exit 1 naming the domain when no ticket adapter applies, or the repo is unknown.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

RES = Path(__file__).resolve().parents[2] / "resources"
ADAPTERS = {"linear", "github-issues"}


def current_repo():
    result = subprocess.run(["git", "remote", "get-url", "origin"],
                            capture_output=True, text=True)
    if result.returncode != 0:
        return None
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", result.stdout.strip())
    return match.group(1) if match else None


def resolve(repo, policy, routing):
    entry = policy.get(repo)
    if entry is None:
        entry = {key.lower(): value for key, value in policy.items()}.get(repo.lower())
    if entry is None:
        raise LookupError(f"repo {repo} not in repo-policy.json (domain unknown)")
    domain = entry.get("domain")
    dest = routing.get("destinations", {}).get(domain)
    if not dest:
        raise LookupError(f"no routing for domain {domain}")
    node = dest.get("code") if isinstance(dest.get("code"), dict) else dest
    adapter = node.get("adapter")
    if adapter not in ADAPTERS:
        raise LookupError(f"no ticket adapter for domain {domain}")
    return {"repo": repo, "domain": domain, "adapter": adapter}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo")
    parser.add_argument("--policy", default=str(RES / "repo-policy.json"))
    parser.add_argument("--routing", default=str(RES / "task-routing.json"))
    args = parser.parse_args(argv)
    repo = args.repo or current_repo()
    if not repo:
        print("cannot determine repo; pass --repo", file=sys.stderr)
        return 1
    try:
        out = resolve(repo, json.loads(Path(args.policy).read_text()),
                      json.loads(Path(args.routing).read_text()))
    except LookupError as err:
        print(f"ERROR: {err}", file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
