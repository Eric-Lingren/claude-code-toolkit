#!/usr/bin/env python3
"""The Regression Queue pane: one row per due skill (watcher-core/view_kit table).

Columns: pick number, skill, test cases, Sonnet tokens, Haiku tokens, minutes (estimate from the
benchmark usage log via learnings-lane/skill_estimate.py; "unmeasured" when the skill has no
history; no model is started to measure it). Typing a pick number (or Enter for 1) approves and
runs that one skill. Nothing else starts a run: anything else is refused.

  queue_view.py [--message M] [--pick LINE]
Tests: scripts/tests/test_skill_regression_watcher_view.py.
"""
import argparse
import glob
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import config  # noqa: E402
import view_kit  # noqa: E402
import watcher  # noqa: E402

sys.path.insert(1, os.path.normpath(os.path.join(HERE, "..", "learnings-lane")))
import skill_estimate  # noqa: E402

HEADER = ("#", "skill", "cases", "sonnet tok", "haiku tok", "minutes")
HELP = "Type a number to run that skill (Enter runs 1). Nothing runs until you do."
REFUSED = "not a pick number. Nothing was started."


def runs_dir(skill, shared_root=None):
    return os.path.join(shared_root or config.SHARED_ROOT, "skills", "improve-skill-benchmarks", "runs", skill)


def case_count(skill, shared_root=None):
    try:
        with open(os.path.join(runs_dir(skill, shared_root), "eval.json")) as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return 0
    return len([s for s in doc.get("scenarios", []) if s.get("source_id") and not s.get("retired")])


def _no_probe():
    return {"tokens": {"sonnet": 0, "haiku": 0, "other": 0}, "minutes": None}


def estimate(skill, shared_root=None):
    logs = glob.glob(os.path.join(runs_dir(skill, shared_root), "**", "run.log.jsonl"), recursive=True)
    return skill_estimate.estimate(skill, logs, probe=_no_probe)


def rows(skills, shared_root=None):
    out = []
    for n, skill in enumerate(skills[:view_kit.MAX_PICK], 1):
        est = estimate(skill, shared_root)
        measured = est["status"] == "measured"
        out.append({"pick": n, "skill": skill, "cases": case_count(skill, shared_root),
                    "sonnet": est["tokens"]["sonnet"] if measured else None,
                    "haiku": est["tokens"]["haiku"] if measured else None,
                    "minutes": est["minutes"] if measured else None})
    return out


def _cell(v, fmt="{}"):
    return "unmeasured" if v is None else fmt.format(v)


def render(shown, message=""):
    lines = [config.WORKSPACE_TITLE, ""]
    lines += view_kit.table(HEADER, [
        (r["pick"], r["skill"], r["cases"], _cell(r["sonnet"], "{:,}"), _cell(r["haiku"], "{:,}"),
         _cell(r["minutes"], "~{}")) for r in shown], empty="(nothing due)")
    lines += ["", HELP]
    if message:
        lines += ["", message.rstrip()]
    return "\n".join(lines)


def spawn(skill, wait=False):
    """Default runner: the accepted run, output appended to watcher.run_log_path(skill). Detached
    unless wait=True (the banner's Run all waits so skills run one after another)."""
    log = watcher.run_log_path(skill)
    os.makedirs(os.path.dirname(log), exist_ok=True)
    with open(log, "ab") as fh:
        proc = subprocess.Popen(watcher.run_command(skill), stdin=subprocess.DEVNULL, stdout=fh, stderr=fh,
                                start_new_session=True)
        if wait:
            proc.wait()


def spawn_wait(skill):
    spawn(skill, wait=True)


def shown_path():
    return os.path.join(config.STATE_DIR, "queue_shown.json")


def save_shown(shown, path=None):
    """Remember which skills each pick number was displayed for, so a later pick acts on that."""
    path = path or shown_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        json.dump([r["skill"] for r in shown], fh)


def load_shown(path=None):
    """Skills as last displayed, or None when nothing was rendered yet."""
    try:
        with open(path or shown_path()) as fh:
            names = json.load(fh)
    except (OSError, ValueError):
        return None
    return [{"pick": n, "skill": s} for n, s in enumerate(names[:view_kit.MAX_PICK], 1)]


def pick(line, shown, runner=spawn):
    """Text for one typed line. Runs exactly the picked skill, only on a valid pick number."""
    n = view_kit.pick_index(line)
    if n is None:
        return f"{line.strip()}: {REFUSED}"
    match = [r for r in shown if r["pick"] == n]
    if not match:
        return f"{line.strip() or n}: no due skill with that number."
    runner(match[0]["skill"])
    return f"Started the {match[0]['skill']} regression suite."


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--message", default="")
    ap.add_argument("--pick")
    args = ap.parse_args(argv)
    if args.pick is not None:
        shown = load_shown()
        if shown is None:
            shown = rows(sorted(watcher.load_state()["prompt"]))
        print(pick(args.pick, shown))
        return 0
    shown = rows(sorted(watcher.load_state()["prompt"]))
    save_shown(shown)
    print(render(shown, args.message))
    return 0


if __name__ == "__main__":
    sys.exit(main())
