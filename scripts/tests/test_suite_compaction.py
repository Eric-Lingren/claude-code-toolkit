"""suite_compaction: thresholds, merge validity, accept. Fake runner only."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "learnings-lane"))
import suite_compaction as sc  # noqa: E402


def test_thresholds():
    assert sc.should_propose([31, 31, 31], 10)
    assert sc.should_propose([1, 1, 1], 101)
    assert not sc.should_propose([30, 30, 30], 100)
    assert sc.should_propose([5, 40, 31, 32], 3)  # last 3 only: median 32
    assert not sc.should_propose([99, 99], 3)  # fewer than 3 runs


def doc():
    scs = [{"name": n, "source_id": n, "correction_kind": "k", "pre_fix_commit": f"c_{n}"} for n in ("a", "b", "c")]
    asr = [{"name": f"x_{n}", "scope": "test_case", "scenario": n, "check": {"kind": "regex", "p": "z" if n != "c" else "q"}} for n in ("a", "b", "c")]
    return {"scenarios": scs, "assertions": asr}


MERGED = {"scenario": {"name": "ab", "source_id": "a", "correction_kind": "k", "held_out": False, "prompt": "p", "context": "c"},
          "assertions": [{"name": "x_ab", "description": "d", "scope": "test_case", "scenario": "ab", "correction_kind": "k",
                          "correction_ids": ["a"], "check": {"kind": "regex", "pattern": "z"}}]}


def test_groups_only_redundant_never_singletons():
    assert sc.redundant_groups(doc()) == [["a", "b"]]


def test_groups_ignore_general_scope_and_other_scenarios():
    d = doc()
    d["assertions"].append({"name": "g", "scope": "general", "check": {"kind": "regex", "p": "q"}})
    d["assertions"].append({"name": "stray", "scope": "test_case", "scenario": "nope", "check": {"kind": "regex", "p": "z"}})
    assert sc.redundant_groups(d) == [["a", "b"]]


def test_judge_only_groups_key_on_description():
    scs = [{"name": n, "source_id": n, "correction_kind": "k"} for n in ("a", "b", "c")]
    desc = {"a": "same", "b": "same", "c": "other"}
    asr = [{"name": f"x_{n}", "scope": "test_case", "scenario": n, "description": desc[n]} for n in desc]
    assert sc.redundant_groups({"scenarios": scs, "assertions": asr}) == [["a", "b"]]


def test_merge_rejected_when_passes_any_pre_fix():
    origs = doc()["scenarios"][:2]
    assert sc.validate_merge(origs, MERGED, lambda case, commit: False) == []
    errs = sc.validate_merge(origs, MERGED, lambda case, commit: commit == "c_b")
    assert len(errs) == 1 and "c_b" in errs[0]
    assert sc.validate_merge([{"name": "z"}], MERGED, lambda *a: False)


def valid_doc():
    scs = [{"name": n, "source_id": n, "correction_kind": "k", "held_out": False, "prompt": "p", "context": "c"} for n in ("a", "b")]
    asr = [{"name": f"x_{n}", "description": "d", "scope": "test_case", "scenario": n, "correction_kind": "k",
            "correction_ids": [n], "check": {"kind": "regex", "pattern": "z"}} for n in ("a", "b")]
    return {"scenarios": scs, "assertions": asr}


def test_accept_retires_originals_adds_merged():
    d = valid_doc()
    out = sc.accept(d, ["a", "b"], MERGED)
    by = {s["name"]: s for s in out["scenarios"]}
    assert by["a"]["retired"] and by["b"]["retired"]
    assert "ab" in by and any(a["name"] == "x_ab" for a in out["assertions"])
    assert "retired" not in d["scenarios"][0]


def test_accept_rejects_command_check():
    import copy
    import pytest
    bad = copy.deepcopy(MERGED)
    bad["assertions"][0]["check"] = {"kind": "command", "cmd": "true"}
    with pytest.raises(ValueError, match="command"):
        sc.accept(valid_doc(), ["a", "b"], bad)


def test_accept_rejects_invalid_merged_case():
    import pytest
    with pytest.raises(ValueError):
        sc.accept(valid_doc(), ["a", "b"], {"scenario": {"name": "ab"}, "assertions": []})


def test_run_minutes_is_wall_clock_for_parallel_calls(tmp_path):
    log = tmp_path / "run.log.jsonl"
    log.write_text("".join(json.dumps({"id": f"c{i}", "duration_ms": 60000, "ended_at": 1000.0, "skill": None}) + "\n" for i in range(4)))
    assert sc.run_minutes(log, "alpha") == 1.0


def test_run_minutes_counts_unkeyed_records_and_ignores_other_skills(tmp_path):
    log = tmp_path / "run.log.jsonl"
    log.write_text(json.dumps({"duration_ms": 60000, "skill": "beta"}) + "\n" + json.dumps({"duration_ms": 120000}) + "\n")
    assert sc.run_minutes(log, "alpha") == 2.0


def test_run_minutes_sums_duration_and_converts_to_minutes(tmp_path):
    log = tmp_path / "run.log.jsonl"
    log.write_text(json.dumps({"skill": "alpha", "duration_ms": 30000}) + "\n" + json.dumps({"skill": "alpha", "duration_ms": 90000}) + "\n")
    assert sc.run_minutes(log, "alpha") == 2.0


def test_run_minutes_skips_bool_duration_and_malformed_lines(tmp_path):
    log = tmp_path / "run.log.jsonl"
    log.write_text(
        json.dumps({"skill": "alpha", "duration_ms": True}) + "\n"
        + "not json{\n"
        + json.dumps([1, 2]) + "\n"
        + json.dumps({"skill": "beta", "duration_ms": 60000}) + "\n"
        + json.dumps({"skill": "alpha", "duration_ms": 60000}) + "\n"
    )
    assert sc.run_minutes(log, "alpha") == 1.0


def test_run_minutes_missing_path_is_zero(tmp_path):
    assert sc.run_minutes(tmp_path / "nope.jsonl", "alpha") == 0.0
