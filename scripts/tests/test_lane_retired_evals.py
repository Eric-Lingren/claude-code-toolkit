"""Retired evals: an eval.json with "retired": true is never scorable, so no benchmark, noise-floor run or test case
is started for that skill. Every other eval.json behaves exactly as before. Nothing here runs a model, gh or a benchmark."""
import importlib.util
import json
from pathlib import Path

import pytest

SHARED = Path(__file__).resolve().parent.parent.parent
LANE = SHARED / "scripts" / "learnings-lane"
RETIRED_SKILLS = ("grill-with-docs", "to-spec", "improve-skill-benchmarks")


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_retired_test", LANE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


config = _load("config")
lb = _load("lane_benchmark")


def make_eval(tmp_path, skill, scenarios, **extra):
    folder = tmp_path / "shared" / "skills" / "improve-skill-benchmarks" / "runs" / skill
    folder.mkdir(parents=True, exist_ok=True)
    doc = dict({"scenarios": [{"name": f"s{i}"} for i in range(scenarios)]}, **extra)
    (folder / "eval.json").write_text(json.dumps(doc))
    return tmp_path / "shared"


# --- characterization: scorable() before the retired rule ----------------------------------------------------------

@pytest.mark.parametrize("count,expected", [(0, False), (4, False), (5, True), (12, True)])
def test_scorable_follows_the_scenario_count(tmp_path, count, expected):
    assert config.scorable("x", make_eval(tmp_path, "x", count)) is expected


def test_scorable_is_false_without_an_eval_json(tmp_path):
    assert config.scorable("absent", tmp_path) is False


def test_scorable_is_false_for_a_malformed_eval_json(tmp_path):
    root = make_eval(tmp_path, "bad", 5)
    (root / "skills" / "improve-skill-benchmarks" / "runs" / "bad" / "eval.json").write_text("{nope")
    assert config.scorable("bad", root) is False


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\\b", None])
def test_scorable_is_false_for_a_non_directory_name(tmp_path, name):
    assert config.scorable(name, make_eval(tmp_path, "x", 5)) is False


@pytest.mark.parametrize("flag", [False, None, 0, "true", "yes", 1])
def test_only_a_true_retired_flag_changes_scorable(tmp_path, flag):
    assert config.scorable("x", make_eval(tmp_path, "x", 5, retired=flag)) is True


# --- the retired rule ---------------------------------------------------------------------------------------------

def test_scorable_is_false_for_a_retired_eval_with_enough_scenarios(tmp_path):
    assert config.scorable("x", make_eval(tmp_path, "x", 9, retired=True)) is False


def test_retiring_one_eval_leaves_the_others_scorable(tmp_path):
    root = make_eval(tmp_path, "old", 9, retired=True)
    make_eval(tmp_path, "live", 9)
    assert config.scorable("old", root) is False
    assert config.scorable("live", root) is True


def test_retired_helper_reads_only_a_true_flag(tmp_path):
    root = make_eval(tmp_path, "old", 9, retired=True)
    make_eval(tmp_path, "live", 9)
    assert config.retired("old", root) is True
    assert config.retired("live", root) is False
    assert config.retired("absent", root) is False


@pytest.mark.parametrize("skill", RETIRED_SKILLS)
def test_the_three_named_evals_are_retired_and_keep_their_files(skill):
    path = SHARED / "skills" / "improve-skill-benchmarks" / "runs" / skill / "eval.json"
    doc = json.loads(path.read_text())
    assert doc["retired"] is True
    assert doc["scenarios"] and doc["assertions"]  # content kept
    assert config.scorable(skill) is False


@pytest.mark.parametrize("skill", ("to-tasks", "tdd", "grill-me"))
def test_the_other_real_evals_are_not_retired(skill):
    assert config.retired(skill) is False
    assert config.scorable(skill) is True


def test_the_retired_to_seed_eval_has_no_eval_json_so_it_is_neither_scorable_nor_flagged():
    # to-seed was retired by renaming its file to eval.legacy.json, not by setting "retired": true
    assert config.scorable("to-seed") is False
    assert config.retired("to-seed") is False


# --- lane_benchmark.candidates never lists a retired skill ---------------------------------------------------------

def _pr(number, target):
    return {"number": number, "state": "MERGED", "merge_sha": f"{number:040x}", "head_branch": f"learnings-lane/{target}",
            "url": f"https://example/pull/{number}", "commit_messages": [f"fix\n\nLearning-Ids: l-{number}"]}


@pytest.mark.parametrize("skill", RETIRED_SKILLS)
def test_candidates_never_lists_a_retired_skill(skill):
    listing = [_pr(1, skill), _pr(2, "to-seed")]
    out = lb.candidates(listing, ["l-1", "l-2"], lambda target: True, {})
    assert [c["target"] for c in out] == ["to-seed"]


def test_candidates_never_lists_a_retired_skill_even_with_a_prior_error_record():
    out = lb.candidates([_pr(1, "to-spec")], [], lambda target: True, {"1": {"status": "error", "attempts": 1}},
                        ignore_cap=True)
    assert out == []
