#!/usr/bin/env python3
"""regression_queue.py: which skills' regression suites are queued and which are due, derived from git.

Usage: regression_queue.py queue|due|claim SKILL|finish SKILL [--repo DIR] [--now EPOCH] [--result TEXT]

What:
  Suite. One regression test case per mistake group: the non-retired scenarios of the skill's eval.json that carry a
    source_id (suite_cases). It is run by the benchmark, never by this module; this module starts no model.
  Queue. A skill with no suite case in its eval.json is never queued. Otherwise a skill is queued when a commit touches its SKILL.md or its directory, or a shared resource, agent or script
    its SKILL.md names (skill_paths), or when a commit to resources/model-tiers.json changes the model it runs on
    (a new Claude model or a tier change: model_changed_skills). The queue holds skills, not changes: many changes to
    one skill are one entry, with the first change time (queued_since) and the latest (last_change).
  Due. A queued skill is due once config.REGRESSION_QUIET_HOURS have passed since its last change, or
    config.REGRESSION_MAX_QUEUED_DAYS since queued_since, but never within config.REGRESSION_MIN_GAP_HOURS of its last
    run. Changes made before the last run are already covered by it and do not queue the skill again.
  Git only. Changes are read from the first-parent history of main (not the checked-out HEAD), each dated by the commit
    that landed it on main (the merge commit for a merged branch), not by the feature commit's own time. Runs are rows
    in config.REGRESSION_RUNS_FILE (committed and pushed by learnings-push), skill dependencies are read from the
    checked-out SKILL.md files. Nothing is read from the machine's state dir, so two machines at the same git state compute the same due set for the same `now`.
  claim/finish append a run row (ran_at, state claimed|done, result); claim is the run time for the cooldown.
  The post-merge job calls `queue` only: it lists what is queued and starts no model.
Tests: scripts/tests/test_regression_queue.py, scripts/tests/test_post_merge_hook.py.
"""
import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("lane_config", HERE / "config.py")

SHARED = "claude-code-shared/"
TIERS_FILE = SHARED + "resources/model-tiers.json"
REF_RE = re.compile(r"(?:resources|scripts|agents)/[A-Za-z0-9_./-]*[A-Za-z0-9_]")


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True).stdout


def skill_names(repo):
    root = Path(repo) / SHARED / "skills"
    return sorted(p.parent.name for p in root.glob("*/SKILL.md"))


def agent_files(repo):
    """{agent name: repo-relative path} for every agents/**/<name>.md."""
    root = Path(repo) / SHARED / "agents"
    return {p.stem: str(p.relative_to(repo)) for p in sorted(root.rglob("*.md"))}


def skill_paths(repo, skill, agents=None):
    """Repo-relative prefixes whose change queues skill: its own dir, paths its SKILL.md names, agents it names."""
    agents = agent_files(repo) if agents is None else agents
    text = (Path(repo) / SHARED / "skills" / skill / "SKILL.md").read_text()
    paths = {f"{SHARED}skills/{skill}"}
    for ref in REF_RE.findall(text):
        paths.add(SHARED + ref.rstrip("/"))
    for name, path in agents.items():
        if re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", text):
            paths.add(path)
    return paths


def touches(path, prefixes):
    return any(path == p or path.startswith(p + "/") for p in prefixes)


def base_ref(repo):
    """The branch changes are counted on: main, else origin/main, else the checked-out HEAD (a repo with no main)."""
    for ref in ("main", "origin/main"):
        try:
            git(repo, "rev-parse", "--verify", "--quiet", ref + "^{commit}")
            return ref
        except subprocess.CalledProcessError:
            continue
    return "HEAD"


def commits(repo):
    """[(sha, commit epoch, [files])] oldest first, one per first-parent step of main.

    A merge dates every change it brought in by the merge's own time and lists the files changed against its first
    parent, so a feature commit made before a run but merged after it counts as a change after that run."""
    out = git(repo, "log", base_ref(repo), "--first-parent", "-m", "--reverse", "--name-only", "--format=@@%H %ct")
    result = []
    for block in out.split("@@")[1:]:
        head, *files = block.strip("\n").split("\n")
        sha, ts = head.split()
        result.append((sha, int(ts), [f for f in files if f]))
    return result


def resolved_models(doc, skills):
    """{skill: model of its tier (the default tier when unlisted)} from a model-tiers.json document."""
    tiers = doc.get("tiers", {})
    out = {}
    for skill in skills:
        tier = doc.get("skills", {}).get(skill, doc.get("default"))
        out[skill] = (tiers.get(tier) or {}).get("model")
    return out


def agent_models(doc):
    tiers = doc.get("tiers", {})
    return {a: (tiers.get(t) or {}).get("model") for a, t in doc.get("agents", {}).items()}


def tiers_pairs(repo, shas):
    """{sha: (tiers before, tiers after)} for each sha, read with one `git cat-file --batch` instead of 3 git calls per sha.

    before is {} when sha has no parent or no readable tiers file there; after likewise."""
    if not shas:
        return {}
    specs = [f"{sha}{sep}:{TIERS_FILE}" for sha in shas for sep in ("^", "")]
    proc = subprocess.run(["git", "cat-file", "--batch"], cwd=repo, input=("\n".join(specs) + "\n").encode(),
                          capture_output=True, check=True)
    out, pos, docs = proc.stdout, 0, []
    for _ in specs:
        nl = out.index(b"\n", pos)
        head = out[pos:nl].split()
        pos = nl + 1
        if len(head) == 3:
            size = int(head[2])
            try:
                docs.append(json.loads(out[pos:pos + size]))
            except ValueError:
                docs.append({})
            pos += size + 1
        else:
            docs.append({})
    return {sha: (docs[2 * i], docs[2 * i + 1]) for i, sha in enumerate(shas)}


def model_changed_skills(skills, agent_deps, before, after):
    """Skills whose own model, or the model of an agent they name, differs between the before and after tiers docs."""
    old, new = resolved_models(before, skills), resolved_models(after, skills)
    old_a, new_a = agent_models(before), agent_models(after)
    changed_agents = {a for a in set(old_a) | set(new_a) if old_a.get(a) != new_a.get(a)}
    return {s for s in skills if old[s] != new[s] or agent_deps[s] & changed_agents}


def change_events(repo):
    """{skill: sorted change epochs} from git history."""
    skills = skill_names(repo)
    agents = agent_files(repo)
    paths = {s: skill_paths(repo, s, agents) for s in skills}
    agent_deps = {s: {n for n, p in agents.items() if p in paths[s]} for s in skills}
    events = {s: [] for s in skills}
    history = commits(repo)
    tiers = tiers_pairs(repo, [sha for sha, _, files in history if TIERS_FILE in files])
    for sha, ts, files in history:
        hit = {s for s in skills if any(touches(f, paths[s]) for f in files)}
        if sha in tiers:
            hit |= model_changed_skills(skills, agent_deps, *tiers[sha])
        for s in hit:
            events[s].append(ts)
    return {s: sorted(set(v)) for s, v in events.items() if v}


def load_runs(repo):
    """{skill: latest run time} from the runs file."""
    path = Path(repo) / config.REGRESSION_RUNS_FILE
    runs = {}
    if path.is_file():
        for n, line in enumerate(path.read_text().splitlines(), 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                skill, ran_at = row["skill"], row["ran_at"]
                if not isinstance(skill, str) or not isinstance(ran_at, (int, float)):
                    raise TypeError("bad field type")
                runs.setdefault(skill, []).append(ran_at)
            except (ValueError, KeyError, TypeError):
                print(f"regression_queue: skipping bad run row {path}:{n}", file=sys.stderr)
    return {s: max(v) for s, v in runs.items()}


def queue_entries(events, last_runs):
    """{skill: {queued_since, last_change, changes}} counting only changes after the skill's last run."""
    out = {}
    for skill, times in events.items():
        pending = [t for t in times if t > last_runs.get(skill, -1)]
        if pending:
            out[skill] = {"queued_since": pending[0], "last_change": pending[-1], "changes": len(pending)}
    return out


def due_skills(queue, last_runs, now):
    """Sorted skills whose suite is due at epoch now."""
    quiet = config.REGRESSION_QUIET_HOURS * 3600
    waited = config.REGRESSION_MAX_QUEUED_DAYS * 86400
    gap = config.REGRESSION_MIN_GAP_HOURS * 3600
    due = []
    for skill, entry in queue.items():
        if skill in last_runs and now - last_runs[skill] < gap:
            continue
        if now - entry["last_change"] >= quiet or now - entry["queued_since"] >= waited:
            due.append(skill)
    return sorted(due)


def has_suite(repo, skill):
    """True when skill's eval.json (read from the checked-out repo) holds at least one suite case."""
    return bool(suite_cases(config.load_benchmark_doc(skill, Path(repo) / SHARED) or {}))


def compute(repo, now):
    runs = load_runs(repo)
    queue = {s: e for s, e in queue_entries(change_events(repo), runs).items() if has_suite(repo, s)}
    return queue, due_skills(queue, runs, now)


def suite_cases(doc):
    """Names of the regression cases in an eval.json document: non-retired scenarios with a source_id."""
    return [s["name"] for s in doc.get("scenarios", []) if s.get("source_id") and not s.get("retired")]


def append_run(repo, skill, ran_at, state, result=None):
    path = Path(repo) / config.REGRESSION_RUNS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps({"skill": skill, "ran_at": ran_at, "state": state, "result": result}, sort_keys=True) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("command", choices=["queue", "due", "claim", "finish"])
    ap.add_argument("skill", nargs="?")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--now", type=int, default=None)
    ap.add_argument("--result", default=None)
    args = ap.parse_args(argv)
    now = int(time.time()) if args.now is None else args.now
    if args.command in ("claim", "finish"):
        if not args.skill:
            ap.error("skill required")
        append_run(args.repo, args.skill, now, "claimed" if args.command == "claim" else "done", args.result)
        return 0
    queue, due = compute(args.repo, now)
    if args.command == "due":
        print("\n".join(due))
    else:
        print(f"regression queue: {len(queue)} skill(s), {len(due)} due")
        for skill, entry in sorted(queue.items()):
            print(f"  {skill}: queued_since {entry['queued_since']}, last_change {entry['last_change']}, "
                  f"{'due' if skill in due else 'waiting'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
