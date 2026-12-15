"""Requirement split step: splitter, script checks, split-checker, needs-human-review, reuse, clusterer input."""
import importlib.util
import json
from pathlib import Path

d = Path(__file__).resolve().parent.parent / "learnings-lane"


def load(name):
    spec = importlib.util.spec_from_file_location(name + "_t", d / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


rs = load("requirement_split")
cfg = load("config")

FIX = "Add a unit test and update the README."
GOOD = {"requirements": [
    {"requirement_id": "R1", "text": "Add a unit test", "source_quote": "Add a unit test"},
    {"requirement_id": "R2", "text": "Update the README", "source_quote": "update the README."}]}
OK = {"ok": True, "lumped": [], "no_concrete_ask": False, "reason": "fine"}


def row(i="a", **kw):
    r = {"schema_version": "2", "id": i, "timestamp": "2026-10-01T00:00:00Z", "type": "self", "reported_by": "t",
         "improves": "alpha", "improves_type": "skill", "cause": "general_best_practice", "cause_label": None,
         "problem": "p", "why_missed": "w", "lesson": "Lesson text.", "fix": FIX,
         "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}], "confidence": "confirmed",
         "status": "captured"}
    r.update(kw)
    return r


class Stub:
    def __init__(self, *outs):
        self.outs, self.calls = list(outs), []

    def __call__(self, req):
        self.calls.append(req)
        return self.outs[min(len(self.calls), len(self.outs)) - 1]


def jsonl(tmp_path, *rows):
    p = tmp_path / "unified-learnings.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return p


def stored(p):
    return [json.loads(line) for line in p.read_text().splitlines()]


def test_good_fix_split_stored_on_row(tmp_path):
    p = jsonl(tmp_path, row())
    out = rs.split_rows([row()], Stub(GOOD), Stub(OK), rs.make_store(p))
    saved = stored(p)[0]
    assert saved["requirements"] == GOOD["requirements"]
    assert saved["requirements_source"] == "fix" and saved["schema_version"] == "3"
    assert out[0]["requirements"] == GOOD["requirements"]


def test_quote_not_in_source_resplits_once_then_needs_human_review_nothing_stored(tmp_path):
    bad = {"requirements": [{"requirement_id": "R1", "text": "x", "source_quote": "Add a unit TEST and more"}]}
    p = jsonl(tmp_path, row())
    splitter, checker = Stub(bad), Stub(OK)
    events = tmp_path / "ev.jsonl"
    out = rs.split_rows([row()], splitter, checker, rs.make_store(p), events)
    assert out == [] and len(splitter.calls) == 2 and checker.calls == []
    assert "errors" in splitter.calls[1] and "not found" in splitter.calls[1]["errors"][0]
    saved = stored(p)[0]
    assert saved["status"] == "needs-human-review" and "requirements" not in saved
    assert json.loads(events.read_text())["event"] == "split_needs_human_review"


def test_resplit_can_recover(tmp_path):
    bad = {"requirements": [{"requirement_id": "R1", "text": "x", "source_quote": "nope"}]}
    p = jsonl(tmp_path, row())
    splitter = Stub(bad, GOOD)
    out = rs.split_rows([row()], splitter, Stub(OK), rs.make_store(p))
    assert len(splitter.calls) == 2 and out[0]["requirements"] == GOOD["requirements"]
    assert stored(p)[0]["requirements"] == GOOD["requirements"]


def test_quotes_not_covering_source_fail_script_check():
    partial = {"requirements": [GOOD["requirements"][0]]}
    errs = rs.script_errors(partial, FIX)
    assert errs and "README" in errs[0]


def test_checker_lumped_rejection_triggers_resplit_with_feedback(tmp_path):
    p = jsonl(tmp_path, row())
    lumped = {"ok": False, "lumped": ["R1"], "no_concrete_ask": False, "reason": "R1 holds two asks"}
    checker = Stub(lumped, OK)
    out = rs.split_rows([row()], Stub(GOOD), checker, rs.make_store(p))
    assert len(checker.calls) == 2 and out


def test_no_fix_splits_from_lesson(tmp_path):
    lesson = "Always run the linter before commit."
    good = {"requirements": [{"requirement_id": "R1", "text": "Run the linter before commit",
                              "source_quote": "Always run the linter before commit."}]}
    r = row(fix="", lesson=lesson)
    p = jsonl(tmp_path, r)
    splitter = Stub(good)
    out = rs.split_rows([r], splitter, Stub(OK), rs.make_store(p))
    assert splitter.calls[0]["source_field"] == "lesson" and splitter.calls[0]["source"] == lesson
    assert stored(p)[0]["requirements_source"] == "lesson" and out[0]["requirements_source"] == "lesson"


def test_lesson_with_no_concrete_ask_goes_to_needs_human_review(tmp_path):
    r = row(fix="", lesson="Care matters.")
    p = jsonl(tmp_path, r)
    out = rs.split_rows([r], Stub({"requirements": []}), Stub(OK), rs.make_store(p))
    assert out == [] and stored(p)[0]["status"] == "needs-human-review"
    # checker path: splitter returns a split, checker says no concrete ask
    q = row(fix="", lesson="Care matters.")
    p2 = jsonl(tmp_path, q)
    split = {"requirements": [{"requirement_id": "R1", "text": "Care", "source_quote": "Care matters."}]}
    checker = Stub({"ok": False, "lumped": [], "no_concrete_ask": True, "reason": "no ask"})
    splitter = Stub(split)
    assert rs.split_rows([q], splitter, checker, rs.make_store(p2)) == []
    assert len(splitter.calls) == 1 and stored(p2)[0]["status"] == "needs-human-review"


def test_second_run_reuses_stored_requirements_with_no_splitter_call(tmp_path):
    p = jsonl(tmp_path, row())
    rs.split_rows([row()], Stub(GOOD), Stub(OK), rs.make_store(p))
    reloaded = stored(p)
    splitter, checker = Stub(GOOD), Stub(OK)
    out = rs.split_rows(reloaded, splitter, checker, rs.make_store(p))
    assert splitter.calls == [] and checker.calls == []
    assert out[0]["requirements"] == GOOD["requirements"]


def test_models_and_prompt_files_are_wired():
    assert cfg.SPLITTER_MODEL and cfg.SPLIT_CHECKER_MODEL
    assert rs.SPLITTER_PROMPT.is_file() and rs.CHECKER_PROMPT.is_file()
    assert rs.SPLITTER_PROMPT.read_text().startswith("ROLE: splitter")
    assert rs.CHECKER_PROMPT.read_text().startswith("ROLE: split-checker")


def test_split_rows_uses_map_fn_and_stores_in_input_order(tmp_path):
    p = jsonl(tmp_path, row("a"), row("b"), row("c"))
    seen = []

    def reversed_map(fn, items):
        seen.extend(i["id"] for i in items)
        return list(reversed([fn(i) for i in reversed(items)]))

    stored_ids = []
    base = rs.make_store(p)

    def store(learning_id, **kw):
        stored_ids.append(learning_id)
        base(learning_id, **kw)

    out = rs.split_rows([row("a"), row("b"), row("c")], Stub(GOOD), Stub(OK), store, map_fn=reversed_map)
    assert seen == ["a", "b", "c"] and stored_ids == ["a", "b", "c"]
    assert [r["id"] for r in out] == ["a", "b", "c"]
