"""eval_eligibility: the 10-correction eligibility rule, kind sorting and the 3-correction applicability rule."""
import importlib.util
import json
from pathlib import Path

import pytest

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_elig", lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ee = _load("eval_eligibility")


def row(skill="demo", status=None, problem="a thing happened", lesson="do better", **extra):
    r = {"type": "self", "improves": skill, "improves_type": "skill", "cause": "other",
         "problem": problem, "lesson": lesson, "id": f"id-{id(object())}"}
    if status:
        r["status"] = status
    r.update(extra)
    return r


def rows_for(skill, n, **kw):
    return [row(skill, **kw) for _ in range(n)]


# --- eligibility ---------------------------------------------------------------------

def test_nine_usable_not_eligible_ten_is():
    assert ee.compute_eligible(rows_for("demo", 9)) == []
    assert ee.compute_eligible(rows_for("demo", 10)) == ["demo"]


def test_invalid_rows_do_not_count():
    rows = rows_for("demo", 9) + rows_for("demo", 5, status="invalid")
    assert ee.compute_eligible(rows) == []


def test_stays_eligible_after_corrections_marked_invalid():
    rows = rows_for("demo", 10)
    eligible = ee.compute_eligible(rows)
    assert eligible == ["demo"]
    for r in rows[:4]:
        r["status"] = "invalid"
    assert ee.compute_eligible(rows) == []  # without memory it would drop out
    assert ee.compute_eligible(rows, prior=eligible) == ["demo"]


def test_state_file_round_trip_keeps_eligibility(tmp_path):
    state = tmp_path / "state.json"
    assert ee.load_state(state) == []
    ee.save_state(state, ["demo"])
    rows = rows_for("demo", 3)
    assert ee.build_report(rows, prior=ee.load_state(state))["eligible"] == ["demo"]


def test_agents_and_other_improves_types_out_of_scope():
    rows = [row("some-agent", improves_type="agent") for _ in range(12)]
    rows += [row("proc", improves_type="process") for _ in range(12)]
    assert ee.compute_eligible(rows) == []


def test_rows_without_improves_ignored():
    rows = [row(None) for _ in range(12)]
    assert ee.compute_eligible(rows) == []


# --- kinds apply ---------------------------------------------------------------------

def _scope_row(skill="demo"):
    return row(skill, problem="the skill went out of scope", lesson="stay in scope")


def test_kind_with_two_corrections_does_not_apply_three_does():
    two = rows_for("demo", 8) + [_scope_row() for _ in range(2)]
    three = rows_for("demo", 7) + [_scope_row() for _ in range(3)]
    assert "scope" not in ee.build_report(two)["skills"]["demo"]["applies"]
    assert "scope" in ee.build_report(three)["skills"]["demo"]["applies"]


def test_validity_applies_for_contract_skill_regardless_of_count():
    rows = rows_for("to-seed", 10)
    assert "validity" in ee.build_report(rows)["skills"]["to-seed"]["applies"]
    assert "validity" not in ee.build_report(rows_for("demo", 10))["skills"]["demo"]["applies"]


def test_validity_for_non_contract_skill_needs_three():
    rows = rows_for("demo", 7) + [row("demo", problem="schema was malformed") for _ in range(3)]
    assert "validity" in ee.build_report(rows)["skills"]["demo"]["applies"]


def test_invalid_corrections_do_not_count_toward_a_kind():
    rows = rows_for("demo", 8) + [_scope_row(), _scope_row()] + [_scope_row()]
    rows[-1]["status"] = "invalid"
    rows += rows_for("demo", 1)
    assert "scope" not in ee.build_report(rows)["skills"]["demo"]["applies"]


# --- cause is never a kind -----------------------------------------------------------

def test_cause_field_never_read_as_kind():
    plain = row(problem="nothing matches here at all", lesson="zzz", cause="other")
    for cause in ("scope", "grounding", "requirement_lost_between_docs", "completeness"):
        r = dict(plain, cause=cause, cause_label="coherence")
        assert ee.classify(r) == ee.classify(plain)


def test_cause_does_not_change_classification_of_matching_text():
    base = row(problem="the draft invented a claim", lesson="stay grounded")
    other = dict(base, cause="scope", cause_label="scope")
    assert ee.classify(base) == ee.classify(other) == ("grounding", True)


def test_cause_not_in_text_fields():
    assert "cause" not in ee.TEXT_FIELDS
    assert "cause_label" not in ee.TEXT_FIELDS


def test_report_kinds_never_use_cause_values():
    rows = [row("demo", cause="requirement_lost_between_docs", problem="x", lesson="y") for _ in range(10)]
    kinds = ee.build_report(rows)["skills"]["demo"]["kinds"]
    assert set(kinds) == {ee.UNSORTED}


# --- sorting and rendering -----------------------------------------------------------

def test_classify_draft_proposed_and_unsorted(monkeypatch):
    assert ee.classify(row(problem="vague wording, unclear", lesson=""))[0] == "clarity"
    monkeypatch.setattr(ee, "PROPOSED_KINDS", {"tooling": [r"\bgripe\b"]})
    kind, draft = ee.classify(row(problem="a gripe about the tool", lesson=""))
    assert (kind, draft) == ("tooling", False)
    assert ee.classify(row(problem="zzz", lesson="qqq")) == (ee.UNSORTED, False)


# --- word match on rows with no stored kind ------------------------------------------

def test_word_match_more_hits_beats_table_order():
    r = row(problem="invented a claim; vague, unclear wording", lesson="")
    assert "correction_kind" not in r
    assert ee.classify(r) == ("clarity", True)


def test_word_match_tie_goes_to_the_earlier_kind():
    assert ee.classify(row(problem="invented and vague", lesson="")) == ("grounding", True)


def test_word_match_reads_lesson_ignoring_case():
    assert ee.classify(row(problem="zzz", lesson="Stay in SCOPE")) == ("scope", True)


# --- stored correction_kind ----------------------------------------------------------

def test_stored_kind_wins_over_conflicting_words():
    r = row(problem="the draft invented a claim", lesson="stay grounded", correction_kind="scope")
    assert ee.classify(r) == ("scope", True)
    assert ee.classify(row(problem="zzz", lesson="qqq", correction_kind="process")) == ("process", True)


def test_stored_proposed_kind_is_known_but_not_draft(monkeypatch):
    monkeypatch.setattr(ee, "PROPOSED_KINDS", {"tooling": [r"\bgripe\b"]})
    assert ee.classify(row(problem="invented", correction_kind="tooling")) == ("tooling", False)


@pytest.mark.parametrize("stored", [None, "", "unsorted", "vibes", "Scope", ["scope"], 3])
def test_absent_unsorted_or_unknown_stored_value_falls_back_to_words(stored):
    extra = {} if stored is None else {"correction_kind": stored}
    assert ee.classify(row(problem="the draft invented a claim", lesson="", **extra)) == ("grounding", True)
    assert ee.classify(row(problem="zzz", lesson="qqq", **extra)) == (ee.UNSORTED, False)


# --- committed kind list -------------------------------------------------------------

COMMITTED_KINDS = ["grounding", "accuracy", "completeness", "coherence", "scope", "clarity", "validity", "process"]


def test_committed_kind_list_is_what_the_script_uses():
    data = json.loads((lane_dir / "correction_kinds.json").read_text())
    assert list(data["kinds"]) == COMMITTED_KINDS
    assert data["proposed"] == {}
    assert ee.KINDS == data["kinds"]
    assert ee.PROPOSED_KINDS == {}


def test_dropped_kinds_are_not_sorted_into():
    # tooling and interaction were reviewed and dropped: such rows are unsorted.
    assert ee.classify(row(problem="zzz tooling gripe", lesson="")) == (ee.UNSORTED, False)


def test_wrong_branch_learning_sorts_to_process():
    r = row(problem="the skill committed on the wrong branch", lesson="check the branch before committing")
    assert ee.classify(r) == ("process", True)
    assert ee.classify(row(problem="a hook blocked the command", lesson="")) == ("process", True)


def test_process_applies_only_at_three_corrections():
    def applies(n):
        rows = rows_for("demo", 10 - n) + rows_for("demo", n, problem="worked on the wrong branch", lesson="")
        return "process" in ee.build_report(rows)["skills"]["demo"]["applies"]
    assert not applies(2)
    assert applies(3)


def test_load_kinds_reads_a_given_file(tmp_path):
    f = tmp_path / "kinds.json"
    f.write_text(json.dumps({"kinds": {"only": [r"x"]}}))
    assert ee.load_kinds(f) == ({"only": [r"x"]}, {})


def test_cli_on_real_learnings_uses_committed_list(capsys):
    assert ee.main(["--examples", "0", "--state", "/nonexistent/state.json"]) == 0
    out = capsys.readouterr().out
    shown = {line.split()[0] for line in out.splitlines() if line.startswith("  ")}
    assert shown <= set(COMMITTED_KINDS) | {ee.UNSORTED}
    assert not shown & {"tooling", "interaction"}


def test_report_lists_example_per_kind_and_renders(tmp_path):
    rows = rows_for("demo", 10, problem="out of scope work", lesson="")
    text = ee.render(ee.build_report(rows))
    assert "Eligible skills (1): demo" in text
    assert "scope" in text and "e.g. out of scope work" in text


def test_cli_prints_draft_list_and_save_writes_state(tmp_path, capsys):
    f = tmp_path / "learnings.jsonl"
    f.write_text("\n".join(json.dumps(r) for r in rows_for("demo", 10)) + "\nnot json\n")
    state = tmp_path / "state.json"
    assert ee.main(["--learnings", str(f), "--state", str(state)]) == 0
    assert "Eligible skills (1): demo" in capsys.readouterr().out
    assert not state.exists()
    assert ee.main(["--learnings", str(f), "--state", str(state), "--save"]) == 0
    assert json.loads(state.read_text()) == {"eligible": ["demo"]}
