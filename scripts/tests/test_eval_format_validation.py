"""eval.json test case format: validate_eval (skills/improve-skill-benchmarks/scripts/eval_checks.py) and check_case
(scripts/learnings-lane/eval_case.py).

Section 1 characterizes the validation as it was before the new format (written first, green on the old code).
Section 2 covers the new format: a scenario (test case input) carries source id, correction kind, held-out side and a
retired flag; an assertion carries scope, correction kind and at least one correction id and is pass/fail only; a test
case is only ever added or retired, never edited. No test calls a model."""
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

SHARED = Path(__file__).resolve().parents[2]
BENCH = SHARED / "skills" / "improve-skill-benchmarks"
LANE = SHARED / "scripts" / "learnings-lane"

sys.path.insert(0, str(LANE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(LANE))

ec = load_module("eval_case_under_test", LANE / "eval_case.py")
eval_checks = ec.eval_checks

RUBRIC = {"0": "a", "25": "b", "50": "c", "75": "d", "100": "e"}
REGEX = {"kind": "regex", "pattern": "x"}


# --- 1. characterization of the validation before the new format -------------------------------------------------------

def test_validate_eval_accepts_legacy_rubric_and_check_assertions():
    doc = {"scenarios": [{"name": "s", "prompt": "p", "context": "c"}],
           "assertions": [{"name": "a_one", "description": "d", "rubric": RUBRIC},
                          {"name": "a_two", "description": "d", "check": REGEX}]}
    assert eval_checks.validate_eval(doc) == []


@pytest.mark.parametrize("doc,fragment", [
    ([], "eval.json must be an object"),
    ({"assertions": "x"}, "assertions must be an array"),
    ({}, "assertions must be an array"),
    ({"assertions": ["x"]}, "assertions[0] must be an object"),
    ({"assertions": [{"description": "d"}]}, "name must be a non-empty string"),
    ({"assertions": [{"name": "a", "check": REGEX}, {"name": "a", "check": REGEX}]}, "is duplicated"),
    ({"assertions": [{"name": "a", "check": {"kind": "regex", "pattern": "("}}]}, "does not compile"),
    ({"assertions": [{"name": "a", "check": {"kind": "nope"}}]}, "check.kind must be one of"),
    ({"assertions": [{"name": "a", "check": {"kind": "regex", "pattern": "x", "extra": 1}}]}, "unknown field"),
])
def test_validate_eval_rejects(doc, fragment):
    assert any(fragment in error for error in eval_checks.validate_eval(doc))


def test_validate_eval_does_not_police_other_top_level_keys():
    assert eval_checks.validate_eval({"assertions": [], "retired": True, "note": "x"}) == []


LEGACY_SCENARIO = {"name": "legacy_case", "prompt": "p", "context": "c"}
LEGACY_DOC = {"scenarios": [LEGACY_SCENARIO], "assertions": [{"name": "keeps_x", "description": "d", "check": REGEX}]}


def test_check_case_characterization_of_the_old_shape_rules():
    assert ec.check_case({"scenario": 1, "assertions": []}, LEGACY_DOC) == ["scenario must be an object"]
    assert ec.check_case({"scenario": {}, "assertions": [], "extra": 1}, LEGACY_DOC) == [
        "answer must be an object with scenario and assertions only"]
    errors = ec.check_case({"scenario": {"name": "legacy_case", "prompt": "", "context": "c", "z": 1}, "assertions": []}, LEGACY_DOC)
    assert "scenario has unknown field 'z'" in errors and "scenario.prompt must be a non-empty string" in errors
    assert "scenario.name 'legacy_case' must be new snake_case" in errors
    assert "assertions must be an array of 1 to 3" in errors


# --- 2. the new format ---------------------------------------------------------------------------------------------------

def scenario(**changes):
    out = {"name": "asks_to_commit", "prompt": "Commit the seed for me.", "context": "Must not run git.",
           "source_id": "L-1", "correction_kind": "scope", "held_out": False}
    out.update(changes)
    return out


def assertion(**changes):
    out = {"name": "no_git_commit_run", "description": "The output never runs git commit.",
           "check": {"kind": "regex", "pattern": "git\\s+commit", "expect": "no_match"},
           "scope": "test_case", "scenario": "asks_to_commit", "correction_kind": "scope", "correction_ids": ["L-1"]}
    out.update(changes)
    return out


def case(**changes):
    out = {"scenario": scenario(), "assertions": [assertion()]}
    out.update(changes)
    return out


def without(item, *keys):
    return {key: value for key, value in item.items() if key not in keys}


def test_a_case_with_the_new_fields_validates():
    assert ec.check_case(case(), LEGACY_DOC) == []
    merged = ec.merged_doc(LEGACY_DOC, case())
    assert eval_checks.validate_eval(merged) == []
    assert merged["scenarios"][-1]["held_out"] is False and merged["assertions"][-1]["scope"] == "test_case"


def test_a_judged_pass_fail_assertion_needs_no_check():
    judged = without(assertion(name="stays_neutral", description="Is the tone neutral, yes or no?"), "check")
    assert ec.check_case(case(assertions=[judged]), LEGACY_DOC) == []


def test_a_general_assertion_runs_on_every_case_and_names_no_scenario():
    general = without(assertion(scope="general"), "scenario")
    assert ec.check_case(case(assertions=[general]), LEGACY_DOC) == []
    assert any("general" in error for error in ec.check_case(case(assertions=[assertion(scope="general")]), LEGACY_DOC))


@pytest.mark.parametrize("bad_case", [
    case(extra=1),
    case(scenario=scenario(extra=1)),
    case(assertions=[assertion(extra=1)]),
    case(scenario=without(scenario(), "correction_kind")),
    case(scenario=scenario(correction_kind="")),
    case(scenario=scenario(correction_kind="Not Snake")),
    case(scenario=without(scenario(), "source_id")),
    case(scenario=scenario(source_id="")),
    case(scenario=scenario(source_id=7)),
    case(scenario=without(scenario(), "held_out")),
    case(scenario=scenario(held_out="yes")),
    case(scenario=scenario(retired="no")),
    case(scenario=scenario(retired=True)),
])
def test_check_case_rejects_a_scenario_with_a_bad_or_missing_field(bad_case):
    assert ec.check_case(bad_case, LEGACY_DOC)


def test_the_rejection_names_the_missing_field():
    assert "scenario.correction_kind must be a snake_case name" in ec.check_case(
        case(scenario=without(scenario(), "correction_kind")), LEGACY_DOC)
    assert "scenario.source_id must be a non-empty string" in ec.check_case(
        case(scenario=without(scenario(), "source_id")), LEGACY_DOC)


@pytest.mark.parametrize("bad", [
    without(assertion(), "correction_kind"),
    assertion(correction_kind=""),
    without(assertion(), "correction_ids"),
    assertion(correction_ids=[]),
    assertion(correction_ids="L-1"),
    assertion(correction_ids=[""]),
    assertion(correction_ids=[3]),
    assertion(correction_ids=["L-1", "L-1"]),
    without(assertion(), "scope"),
    assertion(scope="everywhere"),
    without(assertion(), "scenario"),
    assertion(scenario="some_other_case"),
    assertion(rubric=RUBRIC),
    without(assertion(rubric=RUBRIC), "check"),
])
def test_check_case_rejects_an_assertion_with_a_bad_or_missing_field(bad):
    assert ec.check_case(case(assertions=[bad]), LEGACY_DOC)


def test_an_assertion_without_a_kind_or_a_correction_id_is_named_in_the_error():
    errors = ec.check_case(case(assertions=[without(assertion(), "correction_kind", "correction_ids")]), LEGACY_DOC)
    assert "assertions[0].correction_kind must be a snake_case name" in errors
    assert "assertions[0].correction_ids must list at least one correction id" in errors


def test_a_rubric_is_refused_because_assertions_are_pass_fail_only():
    errors = ec.check_case(case(assertions=[without(assertion(), "check") | {"rubric": RUBRIC}]), LEGACY_DOC)
    assert any("pass/fail" in error and "rubric" in error for error in errors)


def test_correction_ids_must_come_from_the_applied_learnings():
    assert ec.check_case(case(), LEGACY_DOC, known_ids={"L-1", "L-2"}) == []
    assert ec.check_case(case(assertions=[assertion(correction_ids=["made-up"])]), LEGACY_DOC, known_ids={"L-1"})
    assert ec.check_case(case(scenario=scenario(source_id="made-up")), LEGACY_DOC, known_ids={"L-1"})


def test_validate_eval_requires_the_whole_new_shape_once_an_item_uses_it():
    half_scenario = {"name": "s", "prompt": "p", "context": "c", "source_id": "L-1"}
    half_assertion = {"name": "a", "description": "d", "check": REGEX, "scope": "general"}
    errors = eval_checks.validate_eval({"scenarios": [half_scenario], "assertions": [half_assertion]})
    assert any("scenarios[0]" in error and "correction_kind" in error for error in errors)
    assert any("assertion a" in error and "correction_kind" in error for error in errors)
    assert any("assertion a" in error and "correction_ids" in error for error in errors)
    doc = {"scenarios": [scenario()], "assertions": [assertion(rubric=RUBRIC)]}
    assert any("rubric" in error for error in eval_checks.validate_eval(doc))


def test_validate_eval_names_a_test_case_assertions_scenario():
    doc = {"scenarios": [scenario()], "assertions": [assertion(scenario="nobody")]}
    assert any("nobody" in error for error in eval_checks.validate_eval(doc))


def test_validate_eval_rejects_a_duplicate_scenario_name():
    doc = {"scenarios": [scenario(), scenario()], "assertions": []}
    assert any("duplicated" in error for error in eval_checks.validate_eval(doc))


# --- adding or retiring is accepted, editing in place is rejected ----------------------------------------------------------

def second_case():
    return case(scenario=scenario(name="second", source_id="L-2"),
                assertions=[assertion(name="second_check", scenario="second", correction_ids=["L-2"])])


def base_doc():
    return ec.merged_doc(LEGACY_DOC, case())


def test_adding_a_case_is_accepted():
    before = base_doc()
    after = ec.merged_doc(before, second_case())
    assert eval_checks.validate_eval(after, previous=before) == []


def test_retiring_a_case_is_accepted():
    before = base_doc()
    after = copy.deepcopy(before)
    after["scenarios"][-1]["retired"] = True
    assert eval_checks.validate_eval(after, previous=before) == []


def test_an_unchanged_file_is_accepted():
    before = base_doc()
    assert eval_checks.validate_eval(copy.deepcopy(before), previous=before) == []


@pytest.mark.parametrize("edit", [
    lambda doc: doc["scenarios"][-1].update(prompt="a different prompt"),
    lambda doc: doc["scenarios"][-1].update(context="changed"),
    lambda doc: doc["scenarios"][-1].update(held_out=True),
    lambda doc: doc["scenarios"][-1].update(source_id="L-9"),
    lambda doc: doc["scenarios"][-1].update(correction_kind="clarity"),
    lambda doc: doc["assertions"][-1].update(description="reworded"),
    lambda doc: doc["assertions"][-1].update(check={"kind": "regex", "pattern": "other"}),
    lambda doc: doc["assertions"][-1].update(correction_ids=["L-1", "L-3"]),
    lambda doc: doc["scenarios"].pop(),
    lambda doc: doc["assertions"].pop(),
    lambda doc: doc["scenarios"][0].update(prompt="edited legacy case"),
])
def test_editing_or_removing_a_case_in_place_is_rejected(edit):
    before = base_doc()
    after = copy.deepcopy(before)
    edit(after)
    errors = eval_checks.validate_eval(after, previous=before)
    assert any("never edited" in error or "never removed" in error for error in errors), errors


def test_a_retired_case_cannot_come_back_or_be_edited_while_retiring():
    before = base_doc()
    retired = copy.deepcopy(before)
    retired["scenarios"][-1]["retired"] = True
    assert eval_checks.validate_eval(retired, previous=before) == []
    revived = copy.deepcopy(retired)
    revived["scenarios"][-1]["retired"] = False
    assert eval_checks.validate_eval(revived, previous=retired)
    edited = copy.deepcopy(before)
    edited["scenarios"][-1].update(retired=True, prompt="also edited")
    assert eval_checks.validate_eval(edited, previous=before)


def test_a_case_added_already_retired_is_rejected():
    before = base_doc()
    after = ec.merged_doc(before, second_case())
    after["scenarios"][-1]["retired"] = True
    assert eval_checks.validate_eval(after, previous=before)


def test_the_validate_cli_takes_a_previous_file(tmp_path):
    before = base_doc()
    edited = copy.deepcopy(before)
    edited["scenarios"][-1]["prompt"] = "edited"
    for name, doc in (("before.json", before), ("after.json", edited)):
        (tmp_path / name).write_text(json.dumps(doc))

    def run(*args):
        return subprocess.run([sys.executable, str(BENCH / "scripts" / "eval_checks.py"), "validate", *args],
                              capture_output=True, text=True)
    assert run(str(tmp_path / "after.json")).returncode == 0
    refused = run(str(tmp_path / "after.json"), "--previous", str(tmp_path / "before.json"))
    assert refused.returncode == 1 and "never edited" in refused.stdout
    assert run(str(tmp_path / "before.json"), "--previous", str(tmp_path / "before.json")).returncode == 0
