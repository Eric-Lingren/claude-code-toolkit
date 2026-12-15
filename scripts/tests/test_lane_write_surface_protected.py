# test_lane_write_surface_protected.py: the lane cannot edit its own guard rails or gates unattended
# What: enumerates every path the lane can write, push or run as a gate (lane scripts on disk, push allowlist,
#   lane-target files, hooks, launchd plists, git hooks, CI workflows, lane tests, external scripts the lane
#   shells out to) and asserts each matches protected_paths.txt; the lane's own protected_paths.txt and config.py included
# When: run with the lane tests; extend the enumeration when the lane gains a new write path or shells out to a new script
import importlib.util
from pathlib import Path

import pytest

SHARED = Path(__file__).resolve().parents[2]
REPO = SHARED.parent
LANE = SHARED / "scripts" / "learnings-lane"
PROTECTED_DIR = SHARED / "scripts" / "protected-paths"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


checker = _load("wsp_check_protected_paths", PROTECTED_DIR / "check-protected-paths.py")
PATTERNS = checker.load_patterns(PROTECTED_DIR / "protected_paths.txt")


def rel(p):
    return Path(p).resolve().relative_to(REPO).as_posix()


def protected(path):
    return checker.is_protected(path, PATTERNS)


def files_under(d, pattern="*"):
    return sorted(rel(p) for p in Path(d).glob(pattern) if p.is_file() and "__pycache__" not in p.parts)


def lane_config():
    return _load("wsp_lane_config", LANE / "config.py")


# --- the enumerated write surface ---------------------------------------------------------------

def lane_script_files():
    """Every file in the lane dir: scripts, shell, prompts."""
    return files_under(LANE)


def lane_push_files():
    cfg = lane_config()
    return sorted(set(cfg.PUSH_ALLOWLIST))


def hook_and_plist_files():
    return (files_under(SHARED / "hooks") + files_under(SHARED / "launchd") + files_under(REPO / ".githooks")
            + files_under(REPO / ".github" / "workflows"))


def learnings_data_files():
    return files_under(SHARED / "learnings", "**/*")


def lane_test_files():
    tests = SHARED / "scripts" / "tests"
    return (files_under(tests, "test_lane_*.py")
            + files_under(tests, "test_protected_paths.py") + files_under(tests, "conftest.py"))


# External files the lane shells out to or loads as part of a gate or alarm. Editing one changes what the gate
# checks or whether a human is told, so each must need review.
LANE_DEPENDENCIES = [
    "claude-code-shared/scripts/protected-paths/protected_paths.txt",
    "claude-code-shared/scripts/protected-paths/check-protected-paths.py",
    "claude-code-shared/scripts/shared/smoke-test.py",
    "claude-code-shared/scripts/attribution/ci-snapshot-diff.py",
    "claude-code-shared/scripts/notify/notify.sh",
    "claude-code-shared/scripts/idea/pending.sh",
    "claude-code-shared/scripts/shared/change_records_path.py",
    "claude-code-shared/scripts/idea/validate-idea.py",
    "claude-code-shared/skills/improve-skill-benchmarks/SKILL.md",
    "claude-code-shared/skills/improve-skill-benchmarks/scripts/",
    "claude-code-shared/scripts/review-watcher/config.py",
    "claude-code-shared/skills/improve-skill-learnings/SKILL.md",
    "claude-code-shared/settings.json",
    "claude-code-shared/resources/repo-policy.json",
    "run-all-tests.sh",
    ".claude/CLAUDE.md",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".claude/hooks/",
    ".claude/agents/",
    ".claude/commands/",
    ".claude/skills/",
    ".mcp.json",
]


def surface():
    groups = {
        "lane script": lane_script_files(),
        "push allowlist": lane_push_files(),
        "hook / launchd / git hook / workflow": hook_and_plist_files(),
        "learnings data": learnings_data_files(),
        "lane test or gate test": lane_test_files(),
        "lane dependency": LANE_DEPENDENCIES,
    }
    return [(kind, p) for kind, paths in groups.items() for p in paths]


# --- tests --------------------------------------------------------------------------------------

def test_surface_enumeration_is_not_empty():
    kinds = {}
    for kind, _ in surface():
        kinds[kind] = kinds.get(kind, 0) + 1
    for kind in ("lane script", "push allowlist",
                 "hook / launchd / git hook / workflow", "learnings data", "lane test or gate test",
                 "lane dependency"):
        assert kinds.get(kind), f"enumeration found nothing for {kind}"


def test_enumeration_includes_known_guard_rails():
    paths = {p for _, p in surface()}
    for must in ("claude-code-shared/scripts/learnings-lane/config.py",
                 "claude-code-shared/scripts/learnings-lane/procgroup.py",
                 "claude-code-shared/hooks/block-destructive-git.sh",
                 "claude-code-shared/launchd/com.ericlingren.cc-usage-report.plist",
                 "claude-code-shared/learnings/audit/hook-audit.jsonl"):
        assert must in paths, must


@pytest.mark.parametrize("kind,path", surface())
def test_lane_write_surface_path_is_protected(kind, path):
    assert protected(path), f"{kind} {path} is not covered by protected_paths.txt"


@pytest.mark.parametrize("name", ["config.py", "procgroup.py"])
def test_named_lane_guard_rails_match_protected_paths(name):
    path = f"claude-code-shared/scripts/learnings-lane/{name}"
    assert (REPO / path).is_file()
    assert protected(path)


def test_protected_paths_file_and_checker_match_themselves():
    assert protected(rel(PROTECTED_DIR / "protected_paths.txt"))
    assert protected(rel(PROTECTED_DIR / "check-protected-paths.py"))


def test_a_new_file_in_each_surface_folder_is_protected():
    """Folder entries cover files added later; a new lane script or hook needs no list edit."""
    for folder in ("claude-code-shared/scripts/learnings-lane/", "claude-code-shared/hooks/",
                   "claude-code-shared/launchd/", "claude-code-shared/learnings/", ".githooks/",
                   ".github/workflows/", "claude-code-shared/scripts/notify/"):
        assert protected(folder + "brand_new_file.xyz"), folder


def test_lane_target_files_are_protected():
    """validator_stage.type_paths(LANE_TARGET) is what the lane's own headless run may edit."""
    cfg = lane_config()
    prefix = cfg.LANE_SCRIPTS_PREFIX
    assert protected(prefix + "anything.py")
    assert (REPO / prefix).is_dir()


def test_unprotected_skill_is_not_swept_in():
    """Guard against an over-broad entry: an ordinary skill file stays unprotected."""
    assert not protected("claude-code-shared/skills/tdd/SKILL.md")
    assert not protected("README.md")
