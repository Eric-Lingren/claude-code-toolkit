"""eval_onboard: preflight verdict, canary diagnosis, full rebuild decision and stage gating. No model is called."""
import importlib.util
import json
from pathlib import Path

import pytest

d = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("eval_onboard_t", d / "eval_onboard.py")
eo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eo)


def rows(skill="fx", n=12, fixed=12):
    return [{"id": f"L{i}", "status": "applied" if i < fixed else "captured", "improves": skill, "improves_type": "skill",
             "problem": "p", "lesson": "l", **({"merged_sha": f"{i:07d}"} if i < fixed else {})} for i in range(n)]


# --- preflight -------------------------------------------------------------------------------------------------------

def test_preflight_ready_when_expected_admits_reach_the_floor():
    rep = eo.preflight("fx", rows(n=40, fixed=40), skill_md="")
    assert rep["verdict"] == "ready" and rep["expected_admitted"] == 8  # floor(40 * 0.22)
    assert rep["warnings"] == []


def test_preflight_not_ready_names_how_many_learnings_to_apply():
    rep = eo.preflight("fx", rows(n=20, fixed=10), skill_md="")
    assert rep["verdict"] == "not_ready" and rep["expected_admitted"] == 2
    assert any("/improve-skill-learnings" in s and "apply about 22 more" in s for s in rep["next_steps"])


def test_preflight_not_eligible_below_minimum_corrections():
    rep = eo.preflight("fx", rows(n=3, fixed=3), skill_md="", admit_rate=1.0)
    assert rep["verdict"] == "not_ready" and any("not eligible" in s for s in rep["next_steps"])


def test_preflight_warns_when_a_seed_reader_has_no_source_doc_schema():
    md = "---\ndescription: Execute tasks from a tasks JSON file.\n---\n**Consumes:** seed file\n"
    rep = eo.preflight("fx", rows(n=40, fixed=40), skill_md=md)
    assert rep["warnings"] and "SOURCE_DOC_SCHEMAS" in rep["warnings"][0]
    known = eo.preflight("to-tasks", rows("to-tasks", n=40, fixed=40), skill_md=md)
    assert known["warnings"] == []


def test_producing_a_task_file_or_naming_a_seed_caller_is_not_reading_one():
    md = "---\ndescription: Review a diff.\n---\n**Format:** task file\n- `sprout-seed` caller: auto mode\n"
    assert eo.reads_source_doc(md) is False
    assert eo.reads_source_doc("**Consumes:** seed file OR HTML PRD") is True


# --- canary diagnosis ------------------------------------------------------------------------------------------------

def gate(run_dir, scenario, sha, output, votes_by_check):
    g = Path(run_dir, "gate")
    g.mkdir(parents=True, exist_ok=True)
    rec = {"id": scenario, "output": output,
           "assertions": [{"assertion": a, "votes": v} for a, v in votes_by_check.items()]}
    (g / f"{scenario}@{sha}.json").write_text(json.dumps(rec))


def canary(*cases):
    return {"drafted": [{"group_id": g, "scenario": s, "outcome": o} for g, s, o in cases]}


F, T = [False, False, False], [True, True, True]


def test_refused_input_stops_the_canary(tmp_path):
    gate(tmp_path, "a", "1", "ERROR: This seed is in draft status.", {"x": [True, False, False]})
    gate(tmp_path, "a", "2", "Here is the full breakdown.", {"x": T})
    gate(tmp_path, "b", "1", "Plan follows.", {"y": F})
    gate(tmp_path, "b", "2", "Plan follows.", {"y": T})
    r = eo.diagnose(canary(("MG-1", "a", "gate rejected: x"), ("MG-2", "b", "admitted")), tmp_path)
    assert r["verdict"] == "stop" and r["input_refused"] == 1 and r["admitted"] == 1
    assert "refused" in r["reasons"][0]


def test_unpassable_checks_in_two_cases_stop_the_canary(tmp_path):
    for s in ("a", "b"):
        gate(tmp_path, s, "1", "Plan follows.", {"never": F, "ok": [False, False, True]})
        gate(tmp_path, s, "2", "Plan follows.", {"never": F, "ok": T})
    gate(tmp_path, "c", "1", "Plan follows.", {"z": F})
    gate(tmp_path, "c", "2", "Plan follows.", {"z": T})
    r = eo.diagnose(canary(("MG-1", "a", "gate rejected"), ("MG-2", "b", "gate rejected"), ("MG-3", "c", "admitted")),
                    tmp_path)
    assert r["verdict"] == "stop" and r["with_unpassable_check"] == 2
    assert r["cases"][0]["unpassable_checks"] == ["never"]


def test_clean_canary_with_an_admit_says_go(tmp_path):
    gate(tmp_path, "a", "1", "Plan follows.", {"z": F})
    gate(tmp_path, "a", "2", "Plan follows.", {"z": T})
    gate(tmp_path, "b", "1", "Plan follows.", {"z": T})  # redraft: passes before the fix, no after run
    r = eo.diagnose(canary(("MG-1", "a", "admitted"), ("MG-2", "b", "gate redraft: passes before")), tmp_path)
    assert r["verdict"] == "go" and r["redraft"] == 1 and r["reasons"] == []


def test_no_admit_stops_the_canary(tmp_path):
    gate(tmp_path, "b", "1", "Plan follows.", {"z": T})
    r = eo.diagnose(canary(("MG-2", "b", "gate redraft: passes before")), tmp_path)
    assert r["verdict"] == "stop" and r["reasons"] == ["no case admitted"]


# --- full rebuild decision -------------------------------------------------------------------------------------------

def written(n):
    return {"status": "written", "cases": {"cases": n}}


@pytest.mark.parametrize("code,report,trust,want", [
    (0, written(12), {"trusted": True}, "accept"),
    (0, written(10), {"trusted": True}, "accept"),
    (0, written(8), {"trusted": True}, "needs_ok"),
    (0, written(5), {"trusted": True}, "stop"),
    (0, written(12), {"trusted": False}, "stop"),
    (2, None, None, "stop"),
], ids=["over_bar", "at_bar", "between", "under_floor", "untrusted", "failed"])
def test_decision_rule(code, report, trust, want):
    assert eo.decide(code, report, trust)["decision"] == want


# --- stages ----------------------------------------------------------------------------------------------------------

@pytest.fixture
def runs(tmp_path, monkeypatch):
    monkeypatch.setattr(eo, "runs_dir", lambda skill, *_: tmp_path / "runs" / skill)
    monkeypatch.setattr(eo, "onboard_dir", lambda skill, *_: tmp_path / "runs" / skill / "onboard")
    learnings = tmp_path / "l.jsonl"
    learnings.write_text("".join(json.dumps(r) + "\n" for r in rows(n=40, fixed=40)))
    return tmp_path, str(learnings)


def test_paid_stages_refuse_until_the_stage_before_says_go(runs, capsys):
    _tmp, learnings = runs
    assert eo.main(["fx", "canary", "--learnings", learnings]) == 2
    assert eo.main(["fx", "full", "--learnings", learnings]) == 2
    assert "preflight is not ready" in capsys.readouterr().err


def test_canary_stage_runs_limited_rebuild_and_writes_latest(runs, monkeypatch):
    tmp, learnings = runs
    assert eo.main(["fx", "preflight", "--learnings", learnings]) == 0
    seen = []

    def fake(argv, stage_dir):
        seen.append(argv)
        (stage_dir / "canary.json").write_text(json.dumps(canary(("MG-1", "a", "admitted"))))
        gate(stage_dir, "a", "1", "Plan follows.", {"z": F})
        gate(stage_dir, "a", "2", "Plan follows.", {"z": T})
        (stage_dir / "err.log").write_text("model cost this run: $6.1 (90 model calls)\n")
        return 0

    monkeypatch.setattr(eo, "run_rebuild", fake)
    assert eo.main(["fx", "canary", "--learnings", learnings, "--groups", "4"]) == 0
    argv = seen[0]
    assert argv[argv.index("--limit-groups") + 1] == "4" and "--run-dir" in argv[argv.index("--runner-cmd") + 1]
    latest = json.loads((tmp / "runs" / "fx" / "onboard" / "canary-latest.json").read_text())
    assert latest["verdict"] == "go" and latest["cost"] == ["model cost this run: $6.1 (90 model calls)"]


def test_full_stage_applies_the_decision_rule(runs, monkeypatch):
    tmp, learnings = runs
    onboard = tmp / "runs" / "fx" / "onboard"
    onboard.mkdir(parents=True)
    (onboard / "canary-latest.json").write_text(json.dumps({"verdict": "go"}))

    def fake(argv, stage_dir):
        assert "--limit-groups" not in argv
        (stage_dir / "out.log").write_text(json.dumps(written(8)))
        (tmp / "runs" / "fx" / "judge_trust.json").write_text(json.dumps({"trusted": True}))
        return 0

    monkeypatch.setattr(eo, "run_rebuild", fake)
    assert eo.main(["fx", "full", "--learnings", learnings]) == 3
    (dec,) = onboard.glob("full-*/decision.json")
    assert json.loads(dec.read_text())["decision"] == "needs_ok"


# --- next step -------------------------------------------------------------------------------------------------------

def put(onboard, name, obj, mtime=None):
    path = Path(onboard) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))
    if mtime:
        import os
        os.utime(path, (mtime, mtime))


def test_next_step_walks_the_stages_from_saved_files_only(tmp_path):
    ob = tmp_path / "onboard"
    assert eo.next_step("fx", onboard=ob)["stage"] == "preflight"
    put(ob, "preflight.json", {"verdict": "not_ready", "next_steps": ["expected admitted cases 0 < 7: apply about 32 more of its learnings"]})
    assert eo.next_step("fx", onboard=ob) == {"stage": "apply", "summary": "apply about 32 learnings first"}
    put(ob, "preflight.json", {"verdict": "ready", "estimated_full_usd": 30.0})
    assert eo.next_step("fx", onboard=ob)["stage"] == "canary"
    put(ob, "canary-latest.json", {"verdict": "stop", "reasons": ["2 cases hold a check no run can pass"]}, 1000)
    step = eo.next_step("fx", onboard=ob)
    assert step["stage"] == "fix" and "no run can pass" in step["summary"]
    put(ob, "canary-latest.json", {"verdict": "go"}, 1000)
    assert eo.next_step("fx", onboard=ob) == {"stage": "full", "summary": "ready for full rebuild (about 30.0 USD)"}
    put(ob, "full-20261202-2000/decision.json", {"decision": "needs_ok", "admitted": 8, "next": "8 admitted, bar 10"}, 2000)
    assert eo.next_step("fx", onboard=ob) == {"stage": "decide", "summary": "8 admitted, bar 10"}
    put(ob, "full-20261202-2100/decision.json", {"decision": "accept", "admitted": 11}, 3000)
    assert eo.next_step("fx", onboard=ob)["stage"] == "done"


def test_newer_canary_after_a_full_run_points_back_to_full(tmp_path):
    ob = tmp_path / "onboard"
    put(ob, "preflight.json", {"verdict": "ready", "estimated_full_usd": 30.0})
    put(ob, "full-20261202-2000/decision.json", {"decision": "stop", "next": "x"}, 1000)
    put(ob, "canary-latest.json", {"verdict": "go"}, 2000)
    assert eo.next_step("fx", onboard=ob)["stage"] == "full"


def test_next_plan_refreshes_preflight_and_runs_nothing_paid(runs, monkeypatch, capsys):
    tmp, learnings = runs
    monkeypatch.setattr(eo, "run_rebuild", lambda *a: pytest.fail("next must not run a rebuild"))
    assert eo.main(["fx", "next", "--learnings", learnings]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["stage"] == "canary" and plan["estimated_usd"] == 7.0 and plan["command"].endswith("fx canary")
    assert (tmp / "runs" / "fx" / "onboard" / "preflight.json").is_file()


def test_live_fix_commits_move_a_skill_to_canary_without_a_new_preflight(tmp_path):
    ob = tmp_path / "onboard"
    put(ob, "preflight.json", {"verdict": "not_ready", "next_steps": ["apply about 32 more of its learnings"]})
    few = eo.next_step("fx", onboard=ob, rows=rows(n=40, fixed=10))
    assert few == {"stage": "apply", "summary": "apply about 22 learnings first (10 with a fix commit so far)"}
    enough = eo.next_step("fx", onboard=ob, rows=rows(n=40, fixed=32))
    assert enough["stage"] == "canary" and "32 learnings with a fix commit" in enough["summary"]
