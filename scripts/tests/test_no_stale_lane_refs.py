"""No live file points at code the learnings-lane unwind deleted.

The lane consists of the interactive /improve-skill-learnings run, the post-merge write-back, the metrics line and
the benchmark reminders; the unattended pieces (kick, the gate, the evidence ledger, clustering, the launchd job) do
not exist.
This test scans every tracked text file (skills, agents, hooks, settings, scripts, workflows, docs, resources) for the
name of a deleted module, agent, template or state path. A hit means a live file still describes or calls code that
does not exist.

Not scanned (history and data, never rewritten): docs/seeds, docs/tasks (and their trace logs), docs/archive,
docs/handoffs, attribution (change records), the learnings data files, usage reports, and the stray $HOME copy.

ALLOW is the explicit, minimal allow-list of live files that must keep naming a deleted module: the boundary test and
tests whose point is to assert a name is gone. Each entry needs a reason, and an entry that no longer matches fails the
test, so the list only shrinks."""
import importlib.util
import os
import re
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
LANE = ROOT / "claude-code-shared" / "scripts" / "learnings-lane"

NOT_SCANNED = (
    "docs/seeds/", "docs/tasks/", "docs/archive/", "docs/handoffs/", "attribution/",
    "claude-code-shared/learnings/", "claude-code-shared/usage-reports/", "$HOME/",
)
MAX_BYTES = 2_000_000

# Names that are also ordinary words, or the name of a file that still exists elsewhere, match only in a file-name form.
GENERIC_PY_ONLY = {"reconcile", "kick", "pregroup", "migration_audit", "regression_check"}
SPECIAL = {"render-plist": r"learnings-lane/render-plist"}  # the pr-revise and review watchers keep their own render-plist.py
EXTRA = {
    "local.learnings-lane": r"local\.learnings-lane",
    "lane-runs": r"(?<![\w-])lane-runs\b",
    "learnings-lane state dir": r"\.local/state/learnings-lane",
}

# Live files that may still name a deleted module, and why.
ALLOW_FILES = {
    "claude-code-shared/scripts/tests/test_lane_unwind_boundary.py": "the boundary test lists every removed name by design",
    "claude-code-shared/scripts/tests/test_no_stale_lane_refs.py": "this test",
}
ALLOW = {
    ("claude-code-shared/scripts/tests/test_lane_config_trim_characterization.py", "lane_select"):
        "asserts no kept caller references it",
    ("claude-code-shared/scripts/tests/test_lane_config_trim_characterization.py", "reconcile"):
        "asserts drop_audit has no dependency on it",
    ("claude-code-shared/scripts/tests/test_lane_config_trim_characterization.py", "lane_attempts"):
        "REMOVED_NAMES the write-back must not name",
    ("claude-code-shared/scripts/tests/test_lane_config_trim_characterization.py", "verify_comment_quotes"):
        "REMOVED_NAMES the write-back must not name",
    ("claude-code-shared/scripts/tests/test_lane_config_trim_characterization.py", "requirement_ledger"):
        "REMOVED_NAMES the write-back must not name",
    ("claude-code-shared/scripts/tests/test_lane_validator_stage.py", "headless_run"):
        "asserts validator_stage does not import it",
    ("claude-code-shared/scripts/tests/test_lane_validator_stage.py", "cluster_target"):
        "asserts validator_stage does not import it",
    ("claude-code-shared/scripts/tests/test_lane_validator_stage.py", "lane_select"):
        "asserts validator_stage does not import it",
    ("claude-code-shared/scripts/tests/test_lane_validator_stage.py", "validate_run_file"):
        "asserts validator_stage does not import it",
    ("claude-code-shared/scripts/tests/test_lane_draft_stage.py", "gate_runner"):
        "asserts the drafting stage has no reference to it",
    ("claude-code-shared/scripts/tests/test_lane_draft_stage.py", "headless_run"):
        "asserts the drafting stage has no reference to it",
    ("claude-code-shared/scripts/tests/test_improve_skill_learnings_interactive.py", "headless_run"):
        "asserts the skill and driver script no longer name it",
    ("claude-code-shared/scripts/tests/test_improve_skill_learnings_interactive.py", "cluster_target"):
        "asserts the skill and driver script no longer name it",
    ("claude-code-shared/scripts/tests/test_improve_skill_learnings_interactive.py", "lane_select"):
        "asserts the skill and driver script no longer name it",
    ("claude-code-shared/scripts/tests/test_improve_skill_learnings_interactive.py", "requirement_ledger"):
        "asserts the skill and driver script no longer name it",
    ("claude-code-shared/scripts/tests/test_improve_skill_learnings_interactive.py", "replay_review"):
        "asserts the skill and driver script no longer name it",
    ("claude-code-shared/scripts/tests/test_improve_skill_learnings_interactive.py", "gate_runner"):
        "asserts the skill and driver script no longer name it",
    ("claude-code-shared/scripts/tests/test_improve_skill_learnings_interactive.py", "requirement_verifier"):
        "asserts the skill and driver script no longer name it",
    ("claude-code-shared/scripts/tests/test_lane_benchmark_runner.py", "replay_review"):
        "asserts lane_benchmark no longer carries it",
    ("claude-code-shared/scripts/tests/test_lane_state_isolation.py", "lane-runs"):
        "asserts no kept module names the old run dir",
    ("claude-code-shared/scripts/tests/test_lane_state_dir.py", "lane-runs"):
        "asserts the state dir is not the old run dir",
    ("claude-code-shared/scripts/tests/test_lane_state_dir.py", "learnings-lane state dir"):
        "comment: the data move out of the old state dir is a human follow-up",
}


def _load_removed_stems():
    spec = importlib.util.spec_from_file_location("lane_unwind_boundary", HERE / "test_lane_unwind_boundary.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return set(mod.REMOVED)


def _pattern(name):
    if name in SPECIAL:
        return SPECIAL[name]
    if Path(name).suffix:  # lane.sh, verifier_prompt.md, cluster-contract.json ...
        return r"(?<![\w-])" + re.escape(name) + r"(?![\w])"
    if name in GENERIC_PY_ONLY:
        return r"(?<![\w-])" + re.escape(name) + r"\.py\b"
    return r"(?<![\w-])" + re.escape(name) + r"(?![\w])"


def name_patterns():
    pats = {stem: re.compile(_pattern(stem)) for stem in _load_removed_stems()}
    pats.update({pattern_name: re.compile(pattern) for pattern_name, pattern in EXTRA.items()})
    return pats


def tracked_files():
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True).stdout
        names = [path_name for path_name in out.decode("utf-8", "replace").split("\0") if path_name]
    except (OSError, subprocess.CalledProcessError):
        names = []
        for dirpath, dirs, files in os.walk(ROOT):
            dirs[:] = [row for row in dirs if row != ".git"]
            names += [str((Path(dirpath) / filename).relative_to(ROOT)) for filename in files]
    return [name for name in names if not name.startswith(NOT_SCANNED)]


def scan(rel_paths, patterns):
    """{(repo-relative path, name)} for every deleted name a file mentions."""
    found = set()
    for rel in rel_paths:
        file_path = ROOT / rel
        try:
            if not file_path.is_file() or file_path.is_symlink() or file_path.stat().st_size > MAX_BYTES:
                continue
            text = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for name, rx in patterns.items():
            if rx.search(text):
                found.add((rel, name))
    return found


def test_no_live_file_names_a_deleted_lane_module():
    pats = name_patterns()
    hits = {(rel, line_number) for rel, line_number in scan(tracked_files(), pats) if rel not in ALLOW_FILES and (rel, line_number) not in ALLOW}
    assert sorted(hits) == [], "live files still name deleted lane code; rewrite them to the current design"


def test_the_allow_list_is_not_stale():
    pats = name_patterns()
    live = scan(list(ALLOW_FILES) + sorted({path for path, _ in ALLOW}), pats)
    for rel in ALLOW_FILES:
        assert (ROOT / rel).is_file(), f"{rel} is gone: drop it from ALLOW_FILES"
    for (rel, name), reason in ALLOW.items():
        assert reason
        assert (rel, name) in live, f"{rel} no longer names {name}: drop the entry"


def test_the_deleted_files_are_really_gone_from_the_lane_dir():
    kept = {path.name for path in LANE.iterdir()}
    stems = _load_removed_stems()
    gone = {kept_name for kept_name in kept if kept_name in stems or Path(kept_name).stem in stems and Path(kept_name).suffix == ".py"}
    assert gone == set()


def test_the_scan_covers_skills_agents_hooks_workflows_and_settings():
    files = tracked_files()
    for needle in ("claude-code-shared/skills/improve-skill-learnings/SKILL.md", ".githooks/post-merge",
                   "claude-code-shared/agents/registry.json", "claude-code-shared/hooks/benchmark-reminder.sh",
                   ".github/workflows/test.yml", "claude-code-shared/scripts/learnings-lane/config.py"):
        assert needle in files, needle


# --- the matcher itself ----------------------------------------------------------------------------------------------

def _hits(tmp_path, text):
    pats = name_patterns()
    return {pattern_name for pattern_name, rx in pats.items() if rx.search(text)}


def test_matcher_catches_each_kind_of_name(tmp_path):
    assert _hits(tmp_path, "python3 scripts/learnings-lane/headless_run.py --target x") == {"headless_run"}
    assert _hits(tmp_path, "bash scripts/learnings-lane/lane.sh status") == {"lane.sh"}
    assert _hits(tmp_path, "launchctl list local.learnings-lane") == {"local.learnings-lane"}
    assert _hits(tmp_path, "~/.local/state/learnings-lane and ~/lane-runs") == {"learnings-lane state dir", "lane-runs"}
    assert _hits(tmp_path, "learnings-clusterer agent") == {"learnings-clusterer"}
    assert _hits(tmp_path, "see learnings-lane/render-plist.py") == {"render-plist"}


def test_matcher_ignores_kept_neighbours_and_ordinary_words(tmp_path):
    ok = ("lane_writeback.py lane_status.py validator_stage.py interactive_run.py learnings-push.py config.py "
          "pr-revise-watcher/render-plist.py review-watcher/render-plist.py lane-revert-pr.sh "
          "a kick of the ball, to reconcile the accounts, tick_kick.py, test_lane_kick_x, regression_check of output")
    assert _hits(tmp_path, ok) == set()
