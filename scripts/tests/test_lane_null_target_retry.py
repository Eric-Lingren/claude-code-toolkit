"""Null-target retry: candidates limited to the session's skills_run, grounded absence anchor, independent judge."""
import importlib.util
import json
from pathlib import Path

import pytest

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def load(name):
    spec = importlib.util.spec_from_file_location(name + "_t", lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


nt = load("null_target_retry")


def row(row_id="a", **kw):
    entry = {"schema_version": "2", "id": row_id, "timestamp": "2026-10-01T00:00:00Z", "type": "attribution",
         "reported_by": "t", "improves": None, "improves_type": "skill", "cause": "general_best_practice",
         "cause_label": None, "problem": "p", "why_missed": "w", "lesson": "Lesson text.",
         "fix": "Add a rollback step.", "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
         "confidence": "confirmed", "status": "captured", "skills_run": ["alpha", "beta"]}
    entry.update(kw)
    return entry


@pytest.fixture
def skills(tmp_path):
    root = tmp_path / "skills"
    for slug, text in {"alpha": "Alpha skill. Runs the build.", "beta": "Beta skill.\nHas a rollback step.",
                       "gamma": "Gamma skill. Never ran in the session."}.items():
        (root / slug).mkdir(parents=True)
        (root / slug / "SKILL.md").write_text(text)
    return root


def anchor(skills, slug, terms=("rollback",)):
    return {"ref": str(skills / slug / "SKILL.md"), "quote": f"{terms[0]} does not appear in this file",
            "terms": list(terms)}


class Stub:
    def __init__(self, *outs):
        self.outs, self.calls = list(outs), []

    def __call__(self, req):
        self.calls.append(req)
        return self.outs[min(len(self.calls), len(self.outs)) - 1]


PASS = {"verdict": "pass", "reason": "absence holds"}


def jsonl(tmp_path, *rows):
    learnings_path = tmp_path / "unified-learnings.jsonl"
    learnings_path.write_text("".join(json.dumps(entry) + "\n" for entry in rows))
    return learnings_path


def stored(learnings_path):
    return [json.loads(line) for line in learnings_path.read_text().splitlines()]


def test_candidates_are_only_skills_run_of_the_session(skills):
    # gamma has a SKILL.md but did not run; delta ran but has no skill file; duplicate collapses
    entry = row(skills_run=["beta", "delta", "alpha", "beta"])
    assert nt.candidates(entry, skills) == ["beta", "alpha"]


def test_unsafe_skill_names_are_never_probed_or_candidates(tmp_path, skills, monkeypatch):
    # a SKILL.md outside skills_dir reachable through the name must not be a candidate or be touched
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "SKILL.md").write_text("Outside skill.")
    bad = ["../outside", "alpha/../../outside", "..", "a..b", "/abs", "-alpha", ".alpha", "Alpha", "al pha", "alpha/x", ""]
    probed = []
    real = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda self: probed.append(str(self)) or real(self))
    assert nt.candidates(row(skills_run=bad + ["alpha"]), skills) == ["alpha"]
    assert probed == [str(skills / "alpha" / "SKILL.md")]


def test_missing_or_empty_skills_run_has_no_candidates(skills):
    assert nt.candidates(row(skills_run=[]), skills) == []
    entry = row()
    del entry["skills_run"]
    assert nt.candidates(entry, skills) == []


def test_proposer_sees_only_session_skills(tmp_path, skills):
    prop = Stub({"improves": "alpha", "absence_anchor": anchor(skills, "alpha")})
    nt.retry_rows([row()], prop, Stub(PASS), lambda *args: None, skills)
    assert prop.calls[0]["candidates"] == ["alpha", "beta"]
    assert "gamma" not in prop.calls[0]["candidates"]


def test_slug_outside_skills_run_leaves_target_null(tmp_path, skills):
    learnings_path = jsonl(tmp_path, row())
    prop = Stub({"improves": "gamma", "absence_anchor": anchor(skills, "gamma")})
    judge = Stub(PASS)
    got = nt.retry_rows([row()], prop, judge, nt.make_store(learnings_path), skills)
    assert got == {} and stored(learnings_path)[0]["improves"] is None
    assert judge.calls == []


def test_no_skills_run_skips_without_calling_models(tmp_path, skills):
    learnings_path = jsonl(tmp_path, row(skills_run=[]))
    prop, judge = Stub(), Stub()
    assert nt.retry_rows([row(skills_run=[])], prop, judge, nt.make_store(learnings_path), skills) == {}
    assert prop.calls == [] and judge.calls == [] and stored(learnings_path)[0]["improves"] is None


def test_term_present_in_skill_means_no_grounded_absence_and_target_stays_null(tmp_path, skills):
    learnings_path = jsonl(tmp_path, row())
    # beta already has "rollback": the absence claim is false
    prop = Stub({"improves": "beta", "absence_anchor": anchor(skills, "beta", ("Rollback",))})
    judge = Stub(PASS)
    events = tmp_path / "events.jsonl"
    got = nt.retry_rows([row()], prop, judge, nt.make_store(learnings_path), skills, events=events)
    assert got == {} and stored(learnings_path)[0]["improves"] is None
    assert judge.calls == []
    ev = json.loads(events.read_text().splitlines()[0])
    assert ev["event"] == "null_target_retry_left_null" and "absence claim is false" in ev["reason"]


@pytest.mark.parametrize("bad", [None, {}, {"ref": "x", "quote": "q", "terms": ["t"]},
                                 {"ref": "SKILL", "quote": "", "terms": ["t"]},
                                 {"ref": "SKILL", "quote": "q", "terms": []},
                                 {"ref": "SKILL", "quote": "q", "terms": [" "]}])
def test_retry_without_grounded_absence_anchor_leaves_target_null(tmp_path, skills, bad):
    if isinstance(bad, dict) and bad.get("ref") == "SKILL":
        bad = dict(bad, ref=str(skills / "alpha" / "SKILL.md"))
    learnings_path = jsonl(tmp_path, row())
    prop = Stub({"improves": "alpha", "absence_anchor": bad})
    judge = Stub(PASS)
    assert nt.retry_rows([row()], prop, judge, nt.make_store(learnings_path), skills) == {}
    assert stored(learnings_path)[0]["improves"] is None and judge.calls == []


def test_anchor_ref_must_be_candidate_skill_file(skills):
    ok, reason = nt.grounded_absence(anchor(skills, "beta", ("zzz",)), "alpha", skills)
    assert not ok and "alpha" in reason


def test_judge_rejection_leaves_target_null(tmp_path, skills):
    learnings_path = jsonl(tmp_path, row())
    prop = Stub({"improves": "alpha", "absence_anchor": anchor(skills, "alpha")})
    judge = Stub({"verdict": "rejected", "reason": "ask belongs elsewhere"})
    assert nt.retry_rows([row()], prop, judge, nt.make_store(learnings_path), skills) == {}
    assert stored(learnings_path)[0]["improves"] is None


def test_garbage_model_output_leaves_target_null(tmp_path, skills):
    learnings_path = jsonl(tmp_path, row())
    assert nt.retry_rows([row()], Stub("junk"), Stub(PASS), nt.make_store(learnings_path), skills) == {}
    assert nt.retry_rows([row()], Stub({"improves": "alpha", "absence_anchor": anchor(skills, "alpha")}),
                         Stub(None), nt.make_store(learnings_path), skills) == {}
    assert stored(learnings_path)[0]["improves"] is None


def test_grounded_and_judged_retargets_row_through_update_learning(tmp_path, skills):
    learnings_path = jsonl(tmp_path, row())
    prop = Stub({"improves": "alpha", "absence_anchor": anchor(skills, "alpha")})
    judge = Stub(PASS)
    got = nt.retry_rows([row()], prop, judge, nt.make_store(learnings_path), skills)
    assert got == {"a": "alpha"}
    saved = stored(learnings_path)[0]
    assert saved["improves"] == "alpha" and saved["improves_type"] == "skill"
    assert judge.calls[0]["improves"] == "alpha"


def test_rows_with_a_target_or_other_status_are_not_retried(tmp_path, skills):
    prop, judge = Stub(), Stub()
    rows = [row("x", improves="alpha"), row("y", status="rejected", reason="no")]
    assert nt.retry_rows(rows, prop, judge, lambda *args: None, skills) == {}
    assert prop.calls == []


def test_judge_must_be_separate_from_proposer(skills):
    stub = Stub()
    with pytest.raises(ValueError):
        nt.retry_rows([row()], stub, stub, lambda *args: None, skills)


def test_retargets_are_stored_in_one_batch_after_the_pass(tmp_path, skills):
    rows = [row("a"), row("b"), row("c", skills_run=["beta"])]
    learnings_path = jsonl(tmp_path, *rows)
    prop = Stub({"improves": "alpha", "absence_anchor": anchor(skills, "alpha")},
                {"improves": "beta", "absence_anchor": anchor(skills, "beta", ("zzz",))},
                {"improves": "beta", "absence_anchor": anchor(skills, "beta", ("zzz",))})
    batches = []
    got = nt.retry_rows(rows, prop, Stub(PASS), lambda pairs: batches.append(dict(pairs)), skills)
    assert got == {"a": "alpha", "b": "beta", "c": "beta"}
    assert batches == [got]


def test_nothing_retargeted_means_no_store_call(tmp_path, skills):
    calls = []
    got = nt.retry_rows([row()], Stub({"improves": None}), Stub(PASS), lambda pairs: calls.append(pairs), skills)
    assert got == {} and calls == []


def test_make_store_writes_all_rows_with_one_process_spawn(tmp_path, skills, monkeypatch):
    rows = [row("a"), row("b"), row("c")]
    learnings_path = jsonl(tmp_path, *rows)
    spawns = []
    real_run = nt.subprocess.run
    monkeypatch.setattr(nt.subprocess, "run", lambda *args, **kwargs: spawns.append(args) or real_run(*args, **kwargs))
    prop = Stub({"improves": "alpha", "absence_anchor": anchor(skills, "alpha")},
                {"improves": "beta", "absence_anchor": anchor(skills, "beta", ("zzz",))},
                {"improves": "alpha", "absence_anchor": anchor(skills, "alpha")})
    got = nt.retry_rows(rows, prop, Stub(PASS), nt.make_store(learnings_path), skills)
    assert got == {"a": "alpha", "b": "beta", "c": "alpha"}
    assert len(spawns) == 1
    assert [(entry["improves"], entry["improves_type"]) for entry in stored(learnings_path)] == [("alpha", "skill"), ("beta", "skill"),
                                                                       ("alpha", "skill")]


def test_failed_batch_write_does_not_abort_pass_and_logs_store_failed(tmp_path, skills):
    events = tmp_path / "events.jsonl"

    def boom(pairs):
        raise RuntimeError("write failed")

    rows = [row("a"), row("b"), row("c")]
    prop = Stub({"improves": "alpha", "absence_anchor": anchor(skills, "alpha")},
                {"improves": None},
                {"improves": "beta", "absence_anchor": anchor(skills, "beta", ("zzz",))})
    got = nt.retry_rows(rows, prop, Stub(PASS), boom, skills, events=events)
    assert got == {}
    logged = [json.loads(line) for line in events.read_text().splitlines()]
    assert [event["event"] for event in logged] == ["null_target_retry_left_null", "null_target_retry_store_failed",
                                            "null_target_retry_store_failed"]
    failed = [event for event in logged if event["event"] == "null_target_retry_store_failed"]
    assert [(event["learning_id"], event["improves"]) for event in failed] == [("a", "alpha"), ("c", "beta")]
    assert all("write failed" in event["reason"] for event in failed)
    assert len(prop.calls) == 3


def marker(tmp_path):
    return tmp_path / "state" / "null-target-retried.json"


def test_row_left_null_is_not_retried_against_same_skills_run(tmp_path, skills):
    memo_path = marker(tmp_path)
    rows = [row()]
    prop = Stub({"improves": None})
    assert nt.retry_rows(rows, prop, Stub(PASS), lambda *args: None, skills, retried_path=memo_path) == {}
    assert len(prop.calls) == 1
    judge = Stub(PASS)
    assert nt.retry_rows(rows, prop, judge, lambda *args: None, skills, retried_path=memo_path) == {}
    assert len(prop.calls) == 1 and judge.calls == []
    assert json.loads(memo_path.read_text()) == {"a": ["alpha", "beta"]}


def test_row_is_retried_when_its_candidates_changed(tmp_path, skills):
    memo_path = marker(tmp_path)
    prop = Stub({"improves": None})
    nt.retry_rows([row(skills_run=["alpha"])], prop, Stub(PASS), lambda *args: None, skills, retried_path=memo_path)
    nt.retry_rows([row(skills_run=["alpha", "beta"])], prop, Stub(PASS), lambda *args: None, skills, retried_path=memo_path)
    assert len(prop.calls) == 2


def test_judge_rejected_row_is_marked_and_skipped_next_pass(tmp_path, skills):
    memo_path = marker(tmp_path)
    prop = Stub({"improves": "alpha", "absence_anchor": anchor(skills, "alpha")})
    judge = Stub({"verdict": "rejected", "reason": "no"})
    nt.retry_rows([row()], prop, judge, lambda *args: None, skills, retried_path=memo_path)
    nt.retry_rows([row()], prop, judge, lambda *args: None, skills, retried_path=memo_path)
    assert len(prop.calls) == 1 and len(judge.calls) == 1


def test_failed_store_does_not_mark_row_so_it_is_retried(tmp_path, skills):
    memo_path = marker(tmp_path)

    def boom(pairs):
        raise RuntimeError("write failed")

    prop = Stub({"improves": "alpha", "absence_anchor": anchor(skills, "alpha")})
    nt.retry_rows([row()], prop, Stub(PASS), boom, skills, retried_path=memo_path)
    nt.retry_rows([row()], prop, Stub(PASS), boom, skills, retried_path=memo_path)
    assert len(prop.calls) == 2


def test_pass_is_bounded_to_max_rows_and_the_rest_wait_for_the_next_pass(tmp_path, skills):
    memo_path = marker(tmp_path)
    rows = [row("a"), row("b"), row("c")]
    prop = Stub({"improves": None})
    nt.retry_rows(rows, prop, Stub(PASS), lambda *args: None, skills, retried_path=memo_path, max_rows=2)
    assert [call["id"] for call in prop.calls] == ["a", "b"]
    nt.retry_rows(rows, prop, Stub(PASS), lambda *args: None, skills, retried_path=memo_path, max_rows=2)
    assert [call["id"] for call in prop.calls] == ["a", "b", "c"]


def test_rows_without_candidates_do_not_use_the_cap(tmp_path, skills):
    rows = [row("a", skills_run=[]), row("b")]
    prop = Stub({"improves": None})
    nt.retry_rows(rows, prop, Stub(PASS), lambda *args: None, skills, max_rows=1)
    assert [call["id"] for call in prop.calls] == ["b"]


def test_marker_file_unreadable_or_unwritable_does_not_abort_pass(tmp_path, skills):
    memo_path = marker(tmp_path)
    memo_path.parent.mkdir(parents=True)
    memo_path.write_text("not json")
    prop = Stub({"improves": None})
    nt.retry_rows([row()], prop, Stub(PASS), lambda *args: None, skills, retried_path=memo_path)
    assert len(prop.calls) == 1
    blocked = tmp_path / "file"
    blocked.write_text("x")
    nt.retry_rows([row()], prop, Stub(PASS), lambda *args: None, skills, retried_path=blocked / "m.json")
    assert len(prop.calls) == 2


def test_default_cap_and_marker_name_come_from_config():
    assert isinstance(nt.config.NULL_TARGET_RETRY_MAX_ROWS, int) and nt.config.NULL_TARGET_RETRY_MAX_ROWS > 0
    assert nt.default_retried_path().name == nt.config.NULL_TARGET_RETRIED_FILE


# --- owner pass: gate-class candidates instead of skills_run -----------------------------------------------------------

GATES = ["to-seed", "to-tasks", "tdd", "build-code", "pr-code-review"]


@pytest.fixture
def gate_skills(skills):
    for slug in GATES:
        (skills / slug).mkdir(parents=True)
        (skills / slug / "SKILL.md").write_text(f"{slug} skill. Gate for its bug class.")
    return skills


def test_owner_candidates_are_the_five_gate_skills_not_skills_run(gate_skills):
    entry = row(skills_run=["alpha", "beta"])
    assert nt.gate_candidates(entry, gate_skills) == GATES
    assert nt.gate_candidates(row(skills_run=None), gate_skills) == GATES
    assert not set(nt.gate_candidates(entry, gate_skills)) & {"alpha", "beta", "gamma"}


def test_owner_candidate_in_skills_run_is_tried_first(gate_skills):
    entry = row(skills_run=["alpha", "tdd", "pr-code-review", "tdd"])
    assert nt.gate_candidates(entry, gate_skills) == ["tdd", "pr-code-review", "to-seed", "to-tasks", "build-code"]
    prop = Stub({"improves": None})
    nt.owner_pass([entry], prop, Stub(PASS), gate_skills)
    assert prop.calls[0]["candidates"][:2] == ["tdd", "pr-code-review"]
    assert sorted(prop.calls[0]["candidates"]) == sorted(GATES)


def test_owner_pass_promotes_row_with_passing_anchor_and_judge(gate_skills):
    prop = Stub({"improves": "to-tasks", "absence_anchor": anchor(gate_skills, "to-tasks", ("rollback",))})
    judge = Stub(PASS)
    assert nt.owner_pass([row("a")], prop, judge, gate_skills) == {"a": "to-tasks"}
    assert judge.calls[0]["improves"] == "to-tasks" and judge.calls[0]["absence_anchor"]["terms"] == ["rollback"]


def test_owner_pass_row_failing_either_check_stays_unowned(gate_skills):
    (gate_skills / "tdd" / "SKILL.md").write_text("tdd skill. Has a rollback step.")
    present = Stub({"improves": "tdd", "absence_anchor": anchor(gate_skills, "tdd", ("rollback",))})
    judge_unused = Stub(PASS)
    assert nt.owner_pass([row("a")], present, judge_unused, gate_skills) == {}
    assert judge_unused.calls == []
    holds = Stub({"improves": "to-seed", "absence_anchor": anchor(gate_skills, "to-seed", ("rollback",))})
    assert nt.owner_pass([row("b")], holds, Stub({"verdict": "rejected", "reason": "wrong owner"}), gate_skills) == {}


def test_owner_pass_skips_rows_that_already_have_a_target_and_stores_nothing(gate_skills):
    prop = Stub({"improves": "tdd", "absence_anchor": anchor(gate_skills, "tdd", ("rollback",))})
    assert nt.owner_pass([row("a", improves="alpha"), row("b", status="applied")], prop, Stub(PASS), gate_skills) == {}
    assert prop.calls == []


def test_owner_pass_caps_rows_per_pass(gate_skills):
    rows = [row(f"r{index}") for index in range(nt.config.NULL_TARGET_RETRY_MAX_ROWS + 5)]
    prop = Stub({"improves": None})
    nt.owner_pass(rows, prop, Stub(PASS), gate_skills)
    assert len(prop.calls) == nt.config.NULL_TARGET_RETRY_MAX_ROWS
    capped = Stub({"improves": None})
    nt.owner_pass(rows, capped, Stub(PASS), gate_skills, max_rows=3)
    assert len(capped.calls) == 3


def test_owner_pass_with_memo_does_not_repeat_rows_left_unowned(gate_skills, tmp_path):
    memo_path = tmp_path / "state" / "memo.json"
    prop = Stub({"improves": None})
    nt.owner_pass([row("a"), row("b")], prop, Stub(PASS), gate_skills, retried_path=memo_path)
    assert len(prop.calls) == 2
    nt.owner_pass([row("a"), row("b"), row("c")], prop, Stub(PASS), gate_skills, retried_path=memo_path)
    assert len(prop.calls) == 3


def test_owner_pass_runs_model_calls_through_pmap_and_keeps_row_order(gate_skills):
    prop = Stub({"improves": "to-tasks", "absence_anchor": anchor(gate_skills, "to-tasks", ("rollback",))})
    seen = []

    def fake_pmap(fn, items):
        items = list(items)
        seen.append(len(items))
        return [fn(item) for item in reversed(items)][::-1]

    out = nt.owner_pass([row("a"), row("b")], prop, Stub(PASS), gate_skills, pmap=fake_pmap)
    assert seen == [2] and list(out) == ["a", "b"]


def test_retry_rows_default_candidates_stay_skills_run(gate_skills):
    prop = Stub({"improves": None})
    nt.retry_rows([row("a", skills_run=["alpha"])], prop, Stub(PASS), lambda *args: None, gate_skills)
    assert prop.calls[0]["candidates"] == ["alpha"]
