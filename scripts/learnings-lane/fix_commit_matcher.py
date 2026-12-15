#!/usr/bin/env python3
"""fix_commit_matcher.py: propose which commit fixed an unapplied or stale learning that was applied by hand without a trailer.

What: for one skill, lists the commits that touched its files and asks a cheap model (config FIX_COMMIT_MATCHER_MODEL) which
  commit, if any, fixed each learning, from the commit diff and the learning's lesson. Replaces the `git log -S` approach
  (fix_commit_recovery), which matched 0 of 61 to-tasks rows.
  - Rows considered: improves == the skill and status unset, captured or stale. Others are skipped.
  - Candidates per row: only commits made (committer date) after the row's timestamp, since a fix cannot come before
    the mistake. The earliest FIX_COMMIT_MAX_COMMITS of them are sent. A row with no candidate commit gets no model call.
    A row with no readable timestamp gets the newest FIX_COMMIT_MAX_COMMITS commits.
  - Diffs: only the added lines of the skill's files, under their "+++ b/<path>" line, capped at FIX_COMMIT_DIFF_CHARS.
  - Squash commits: a proposed commit whose subject ends in "(#N)" and that has one parent is likely a PR squash. Its
    proposal gets "squash_pr": N, so the reviewer looks in that PR's own commits for the one that made the change.
  - matcher(request) returns {"commit", "reason", "confidence"}. A commit not in the list sent is treated as no candidate.
  - propose writes a proposal file ONLY: {"skill", "model", "proposals": [{id, commit, reason, confidence[, squash_pr]}],
    "no_candidate": [ids]}.
    It never writes the learnings file.
  - apply reads a proposal file and writes nothing unless approved: --approve ID (repeatable) or --approve-all. Each approved
    row is set through update-learning.py (--status applied --merged-sha <commit>).
  - Cost: the claude call goes through validator_stage.shell_agent, so with LANE_COST_FILE set each call's cost is logged with its model.
CLI: fix_commit_matcher.py propose <skill> --out FILE [--learnings FILE] [--repo DIR]   prints proposal and no-candidate counts.
     fix_commit_matcher.py apply FILE (--approve ID ... | --approve-all)
"""
import argparse
import json
import re
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", HERE / "config.py")
validator_stage = load_module("validator_stage", HERE / "validator_stage.py")

PROMPT = HERE / "fix_commit_matcher_prompt.md"
UPDATE_LEARNING = HERE.parent / "learning" / "update-learning.py"
ELIGIBLE_STATUSES = (None, "captured", "stale")
CONFIDENCES = ("high", "medium", "low")
SQUASH_SUBJECT = re.compile(r"\(#(\d+)\)$")
SENT_FIELDS = ("sha", "subject", "diff")


def make_matcher():
    """Matcher backed by claude -p with the step's own model setting."""
    return validator_stage.shell_agent(shlex.join(
        [validator_stage.claude_bin(), "-p", PROMPT.read_text(), "--model", config.FIX_COMMIT_MATCHER_MODEL,
         *config.CLAUDE_RESTRICT_ARGS, *validator_stage.cost_args()]))


def skill_paths(skill):
    return [f"claude-code-shared/skills/{skill}"]


def _git(repo, *args):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def parse_time(text):
    """Aware datetime from an ISO 8601 string (a trailing Z is accepted), or None."""
    try:
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else None


def added_lines(diff):
    """Only the file headers and added lines of a unified diff."""
    return "\n".join(line for line in diff.splitlines() if line.startswith("+")) + "\n"


def list_commits(repo, skill, paths=None):
    """Newest-first commits touching the skill's files: [{sha, subject, diff, date, parents}], diff capped."""
    paths = paths or skill_paths(skill)
    out = _git(repo, "log", "--format=%H%x09%cI%x09%P%x09%s", "--", *paths)
    commits = []
    for line in out.splitlines():
        sha, date, parents, subject = line.split("\t", 3)
        diff = added_lines(_git(repo, "show", "-U0", "--format=", sha, "--", *paths))
        commits.append({"sha": sha, "subject": subject, "diff": diff[:config.FIX_COMMIT_DIFF_CHARS],
                        "date": parse_time(date), "parents": len(parents.split())})
    return commits


def candidates(row, commits):
    """The commits sent for one row: the earliest made after its capture, or the newest when it has no timestamp."""
    captured = parse_time(row.get("timestamp"))
    if captured is None:
        return commits[:config.FIX_COMMIT_MAX_COMMITS]
    later = [commit for commit in commits if commit.get("date") and commit["date"] > captured]
    return later[-config.FIX_COMMIT_MAX_COMMITS:]


def squash_pr(commit):
    """The PR number when the commit looks like a PR squash (one parent, subject ending in "(#N)"), else None."""
    match = SQUASH_SUBJECT.search(commit.get("subject", ""))
    return int(match.group(1)) if match and commit.get("parents") == 1 else None


def eligible(rows, skill):
    return [r for r in rows if r.get("improves") == skill and r.get("status") in ELIGIBLE_STATUSES]


def match_row(row, commits, matcher):
    """(commit sha | None, reason, confidence) for one row; malformed or unknown answers mean no candidate."""
    sent = [{key: commit.get(key) for key in SENT_FIELDS} for commit in commits]
    request = {"learning": {"id": row.get("id"), "lesson": row.get("lesson"), "fix": row.get("fix")}, "commits": sent}
    try:
        out = matcher(request)
    except Exception as e:  # one failed call leaves that row without a candidate
        return None, f"model call failed: {e}", None
    if not isinstance(out, dict):
        return None, "", None
    reason = " ".join(str(out.get("reason") or "").split())
    sha = out.get("commit")
    if sha not in {c["sha"] for c in commits}:
        return None, reason, None
    conf = out.get("confidence")
    return sha, reason, conf if conf in CONFIDENCES else "low"


def propose(skill, rows, repo, matcher, commits=None):
    commits = list_commits(repo, skill) if commits is None else commits
    result = {"skill": skill, "model": config.FIX_COMMIT_MATCHER_MODEL, "proposals": [], "no_candidate": []}
    for row in eligible(rows, skill):
        sent = candidates(row, commits)
        sha, reason, conf = match_row(row, sent, matcher) if sent else (None, "", None)
        if not sha:
            result["no_candidate"].append(row["id"])
            continue
        proposal = {"id": row["id"], "commit": sha, "reason": reason, "confidence": conf}
        pr_number = squash_pr(next(commit for commit in sent if commit["sha"] == sha))
        if pr_number is not None:
            proposal["squash_pr"] = pr_number
        result["proposals"].append(proposal)
    return result


def apply_proposals(proposal, approved_ids, approve_all=False, runner=subprocess.run):
    """Set approved rows through update-learning.py. Nothing approved: nothing written. Returns the ids written."""
    if not approve_all and not approved_ids:
        return []
    wanted = {p["id"]: p for p in proposal.get("proposals", [])}
    ids = list(wanted) if approve_all else [i for i in approved_ids if i in wanted]
    written = []
    for i in ids:
        r = runner([sys.executable, str(UPDATE_LEARNING), "--id", i, "--status", "applied", "--merged-sha", wanted[i]["commit"]],
                   capture_output=True, text=True)
        if r.returncode == 0:
            written.append(i)
        else:
            print(f"update failed for {i}: {(r.stderr or r.stdout).strip()}", file=sys.stderr)
    return written


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("propose")
    p.add_argument("skill")
    p.add_argument("--out", required=True, help="proposal file to write; never the learnings file")
    p.add_argument("--learnings", default=str(config.UNIFIED))
    p.add_argument("--repo", default=".")
    a = sub.add_parser("apply")
    a.add_argument("proposal")
    a.add_argument("--approve", action="append", default=[], metavar="ID")
    a.add_argument("--approve-all", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "propose":
        if Path(args.out).resolve() == Path(args.learnings).resolve():
            print("--out must not be the learnings file", file=sys.stderr)
            return 1
        rows = config.read_jsonl(args.learnings, dicts_only=True)
        result = propose(args.skill, rows, args.repo, make_matcher())
        Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
        squashed = sum(1 for proposal in result["proposals"] if "squash_pr" in proposal)
        print(f"{args.skill}: {len(result['proposals'])} proposals, {len(result['no_candidate'])} rows with no candidate")
        if squashed:
            print(f"{squashed} proposals point at a PR squash commit (squash_pr): find the PR's own commit that made "
                  "the change, and approve that one instead")
        return 0
    proposal = json.loads(Path(args.proposal).read_text())
    written = apply_proposals(proposal, args.approve, args.approve_all)
    print(f"wrote {len(written)} rows" if written else "no approval flag or no matching id: nothing written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
