"""Naming guard for test files that were cleaned of single-letter locals."""

import ast
import pathlib

import pytest

TESTS_DIR = pathlib.Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent

# file -> single-letter names that must not come back as local variables
CLEANED = {
    "test_correction_rate.py": {"t", "r"},
    "test_change_records_backfill.py": {"r", "u"},
}

# files (relative to scripts/) with no single-letter local, parameter or except-as name at all
CLEANED_FILES = [
    "learning/rewrite-evidence-paths.py",
    "learnings-lane/null_target_retry.py",
    "shared/evidence_paths.py",
    "shared/learning_counts.py",
    "shared/unit_kind.py",
    "shared/tests/test_unit_kind.py",
    "tests/test_attribution_tracer_agent.py",
    "tests/test_branch_to_seed.py",
    "tests/test_lane_null_target_retry.py",
    "tests/test_lane_status_counts.py",
    "tests/test_log_learning_evidence_paths.py",
    "tests/test_naming_conventions.py",
    "tests/test_rewrite_evidence_paths.py",
    "tests/test_test_workflow.py",
]

# files (relative to scripts/) that still hold older single-letter names elsewhere:
# only the listed functions are guarded
CLEANED_FUNCTIONS = {
    "learning/load-change-diff.py": {"_zero_context_hunks"},
    "tests/test_cc_usage_snapshots.py": {"test_weekly_run_default_dir_matches_benchmark_default"},
    "tests/test_drift_alert.py": {
        "test_learnings_tagged_to_same_change_share_one_alert",
        "test_tagged_learning_without_id_alerts_as_unknown",
        "test_learnings_tagged_to_different_changes_or_skills_stay_separate",
        "test_characterization_suspect_requires_matching_name",
        "test_agent_change_is_not_a_suspect_for_same_named_skill",
        "test_drift_alert_suspects_are_skill_units_only",
        "test_agent_learning_regression_lists_agent_unit_suspects",
    },
    "tests/test_tag_attribution.py": {
        "test_learning_without_improves_type_never_matches_skill_unit",
        "test_applied_rows_scanned_once_per_tag_call",
    },
    "tests/test_verify_regression_tag.py": {
        "test_one_git_diff_per_check_and_no_u0_run",
        "test_derived_hunks_match_git_u0",
        "test_derived_hunks_match_git_u0_for_whole_file_changes",
        "test_change_records_loaded_once_per_run",
    },
    "tests/test_write_change_records.py": {
        "test_snapshot_lookup_filters_runs_on_event_and_success",
        "test_manual_merge_without_pr_ref_skips_gh_lookup",
        "test_ignored_cache_path_is_none_when_rev_parse_prints_nothing",
    },
}

# functions that still hold older single-letter names: only the listed names are guarded
CLEANED_NAMES = {
    "learning/log-learning.py": {"_verify_regression_tag": {"c"}},
    "usage/drift-alert.py": {"detect": {"i"}},
}


def _single_letter_bindings(tree):
    """(line, name) for every one-letter variable, parameter or `except ... as` name; `_` is allowed."""
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            name = node.id
        elif isinstance(node, ast.arg):
            name = node.arg
        elif isinstance(node, ast.ExceptHandler):
            name = node.name or ""
        else:
            continue
        if len(name) == 1 and name != "_":
            found.add((node.lineno, name))
    return sorted(found)


@pytest.mark.parametrize("filename", sorted(CLEANED))
def test_no_single_letter_locals(filename):
    tree = ast.parse((TESTS_DIR / filename).read_text())
    offenders = sorted(
        {(node.lineno, node.id) for node in ast.walk(tree)
         if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
         and node.id in CLEANED[filename]})
    assert not offenders, f"single-letter names in {filename}: {offenders}"


def test_log_learning_banners_name_behavior_not_a_workstream():
    banners = [line for line in (TESTS_DIR / "test_log_learning.py").read_text().splitlines()
               if line.startswith("# ──")]
    assert banners
    assert not [banner for banner in banners if "spine" in banner.lower()], banners
    assert any("Stamped fields" in banner for banner in banners), banners


@pytest.mark.parametrize("relpath", CLEANED_FILES)
def test_cleaned_files_have_no_single_letter_names(relpath):
    tree = ast.parse((SCRIPTS_DIR / relpath).read_text())
    offenders = _single_letter_bindings(tree)
    assert not offenders, f"single-letter names in {relpath}: {offenders}"


@pytest.mark.parametrize("relpath", sorted(CLEANED_FUNCTIONS))
def test_cleaned_functions_have_no_single_letter_names(relpath):
    tree = ast.parse((SCRIPTS_DIR / relpath).read_text())
    wanted = CLEANED_FUNCTIONS[relpath]
    functions = [node for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in wanted]
    assert {function.name for function in functions} == wanted, f"guarded function missing from {relpath}"
    offenders = sorted({(function.name, line, name) for function in functions
                        for line, name in _single_letter_bindings(function)})
    assert not offenders, f"single-letter names in {relpath}: {offenders}"


@pytest.mark.parametrize("relpath", sorted(CLEANED_NAMES))
def test_cleaned_names_do_not_return_in_their_functions(relpath):
    tree = ast.parse((SCRIPTS_DIR / relpath).read_text())
    guarded = CLEANED_NAMES[relpath]
    functions = [node for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in guarded]
    assert {function.name for function in functions} == set(guarded), f"guarded function missing from {relpath}"
    offenders = sorted({(function.name, line, name) for function in functions
                        for line, name in _single_letter_bindings(function)
                        if name in guarded[function.name]})
    assert not offenders, f"single-letter names in {relpath}: {offenders}"
