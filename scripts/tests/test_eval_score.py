"""eval_score: 2-of-3 votes, equal weight per applicable kind, drop-out, incomplete runs, shared-case compare."""
import importlib.util
import json
from pathlib import Path

path = Path(__file__).resolve().parent.parent / "learnings-lane" / "eval_score.py"
spec = importlib.util.spec_from_file_location("eval_score_t", path)
es = importlib.util.module_from_spec(spec)
spec.loader.exec_module(es)

P, F = "pass", "fail"


def a(kind, *votes):
    return {"correction_kind": kind, "votes": list(votes)}


def case(cid, *assertions, **extra):
    return {"id": cid, "assertions": list(assertions), **extra}


def test_two_of_three_decides_and_split_fails():
    assert es.assertion_outcome(a("x", P, P, F)) is True
    assert es.assertion_outcome(a("x", P, F, F)) is False
    assert es.assertion_outcome(a("x", F, F, F)) is False


def test_kind_weights_split_equally():
    c = case("c1", a("A", P, P, P), a("A", F, F, F), a("B", P, P, P))
    assert es.case_score(c, {"A", "B"}) == ("scored", 0.5 * 0.5 + 0.5)
    c = case("c1", a("A", P, P, P), a("A", P, P, P), a("B", F, F, F))
    assert es.case_score(c, {"A", "B"})[1] == 0.5


def test_non_applicable_kind_drops_out_without_free_points():
    c = case("c1", a("A", F, F, F), a("B", P, P, P))
    assert es.case_score(c, {"A"})[1] == 0.0
    assert es.case_score(case("c2", a("B", P, P, P)), {"A"}) == ("skipped", None)
    res = es.score({"cases": [case("c1", a("B", P, P, P))]}, {"A"})
    assert res["complete"] and res["score"] is None


def test_unfinished_run_reports_incomplete_no_score():
    run = {"cases": [case("c1", a("A", P, P, P)), case("c2", a("A", P, P)), case("c3", a("A", P, P, P))]}
    res = es.score(run, {"A"})
    assert res == {"complete": False, "message": "incomplete, 2 of 3 test cases"}
    assert "score" not in res
    res = es.score({"cases": [case("c1", a("A", P, P, P))], "total_cases": 4}, {"A"})
    assert res["message"] == "incomplete, 1 of 4 test cases"


def test_compare_uses_shared_non_retired_cases():
    r1 = {"cases": [case("c1", a("A", P, P, P)), case("c2", a("A", F, F, F)), case("c3", a("A", F, F, F), retired=True)]}
    r2 = {"cases": [case("c1", a("A", F, F, F)), case("c3", a("A", P, P, P)), case("c4", a("A", P, P, P))]}
    out = es.compare(r1, r2, {"A"})
    assert out["shared_cases"] == ["c1"]
    assert (out["a"], out["b"], out["delta"]) == (1.0, 0.0, -1.0)


def test_retired_skipped_in_score():
    run = {"cases": [case("c1", a("A", P, P, P)), case("c2", a("A", F, F, F), retired=True)]}
    assert es.score(run, {"A"})["score"] == 1.0


def test_split_report_shows_both_scores_and_flags_a_big_gap():
    cases = [case("t1", a("A", P, P, P)), case("h1", a("A", F, F, F), held_out=True)]
    r = es.split_report({"cases": cases}, {"A"}, gap=0.15)
    assert (r["tuning"], r["held_out"], r["gap"], r["overfit"]) == (1.0, 0.0, 1.0, True)


def test_split_report_no_flag_within_gap():
    cases = [case("t1", a("A", P, P, P)), case("h1", a("A", P, P, P), held_out=True)]
    r = es.split_report({"cases": cases}, {"A"}, gap=0.15)
    assert r["overfit"] is False and r["gap"] == 0


def test_split_report_gap_from_config_and_incomplete_gives_no_scores():
    assert es.HELD_OUT_GAP > 0
    cases = [case("t1", a("A", P, P)), case("h1", a("A", P, P, P), held_out=True)]
    r = es.split_report({"cases": cases}, {"A"})
    assert r["complete"] is False and "incomplete" in r["message"]


def test_scripted_result_overrides_conflicting_votes():
    assert es.assertion_outcome({"correction_kind": "A", "result": False, "votes": [P, P, P]}) is False
    assert es.assertion_outcome({"correction_kind": "A", "result": True, "votes": [F, F, F]}) is True
    # scripted result finishes an assertion that has no votes at all
    assert es.assertion_outcome({"correction_kind": "A", "result": True}) is True
    # non-bool result is ignored; falls back to votes
    assert es.assertion_outcome({"correction_kind": "A", "result": "yes", "votes": [P, P, F]}) is True


def _write(tmp_path, name, data):
    p = tmp_path / name
    p.write_text(json.dumps(data))
    return str(p)


def test_main_plain_score_exit_zero(tmp_path, capsys):
    f = _write(tmp_path, "r.json", {"cases": [case("c1", a("A", P, P, P))]})
    assert es.main([f, "--applicable", "A"]) == 0
    assert json.loads(capsys.readouterr().out)["score"] == 1.0


def test_main_incomplete_exits_one(tmp_path, capsys):
    f = _write(tmp_path, "r.json", {"cases": [case("c1", a("A", P, P))]})
    assert es.main([f, "--applicable", "A"]) == 1
    assert "incomplete, 0 of 1 test cases" in capsys.readouterr().out


def test_main_split(tmp_path, capsys):
    f = _write(tmp_path, "r.json", {"cases": [case("t1", a("A", P, P, P)), case("h1", a("A", F, F, F), held_out=True)]})
    assert es.main([f, "--applicable", "A", "--split"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["tuning"], out["held_out"], out["overfit"]) == (1.0, 0.0, True)


def test_main_against_compares_shared_cases(tmp_path, capsys):
    f1 = _write(tmp_path, "a.json", {"cases": [case("c1", a("A", F, F, F)), case("only_a", a("A", P, P, P))]})
    f2 = _write(tmp_path, "b.json", {"cases": [case("c1", a("A", P, P, P))]})
    assert es.main([f1, "--applicable", "A", "--against", f2]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["shared_cases"] == ["c1"] and out["delta"] == 1.0


def test_main_against_incomplete_exits_one(tmp_path):
    f1 = _write(tmp_path, "a.json", {"cases": [case("c1", a("A", P, P))]})
    f2 = _write(tmp_path, "b.json", {"cases": [case("c1", a("A", P, P, P))]})
    assert es.main([f1, "--applicable", "A", "--against", f2]) == 1
