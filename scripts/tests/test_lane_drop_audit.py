import importlib.util
import json
import re
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
LANE = HERE.parent / "learnings-lane"
SHARED = HERE.parent.parent


def load(name):
    spec = importlib.util.spec_from_file_location(name, LANE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


da = load("drop_audit")
hr = load("validator_stage")

FALSE_ID = "31d7dc8d-ca08-422c-add2-0bb1b91c8858"


def row(i, status="invalid", reason="contradicts_shared_resource", **kw):
    record = {"id": i, "status": status, "problem": f"p{i}", "fix": f"f{i}"}
    if reason is not None:
        record["reason"] = reason
    record.update(kw)
    return record


def pool(n=30):
    rows = [row(f"id{i:03d}", reason=("contradicts_shared_resource" if i % 2 else "file_not_found")) for i in range(n)]
    rows += [{"id": "live1", "status": "captured"}, {"id": "app1", "status": "applied"}]
    return rows


def test_dropped_keeps_stale_and_invalid_only_sorted_by_id():
    rows = [row("b"), row("a", status="stale", reason="already_applied"), {"id": "c", "status": "applied"},
            {"id": "d", "status": "captured"}, {"status": "invalid"}]
    assert [entry["id"] for entry in da.dropped(rows)] == ["a", "b"]
    assert [entry["id"] for entry in da.dropped(rows, "already_applied")] == ["a"]


def test_sample_is_deterministic_for_a_seed_and_independent_of_file_order():
    rows = pool()
    sample = da.sample_dropped(rows, 5, seed=7)
    assert sample == da.sample_dropped(rows, 5, seed=7)
    assert sample == da.sample_dropped(list(reversed(rows)), 5, seed=7)
    assert len(sample) == 5 and len({entry["id"] for entry in sample}) == 5
    assert all(entry["status"] in da.DROPPED_STATUSES for entry in sample)
    assert [entry["id"] for entry in sample] != [entry["id"] for entry in da.sample_dropped(rows, 5, seed=8)]


def test_sample_returns_whole_pool_when_n_exceeds_it_and_filters_by_reason():
    rows = pool(6)
    assert len(da.sample_dropped(rows, 100)) == 6
    only = da.sample_dropped(rows, 100, reason="file_not_found")
    assert only and all(entry["reason"] == "file_not_found" for entry in only)
    assert da.sample_dropped(rows, 0) == []


def test_rate_counts_false_drops_per_reason_and_overall():
    rows = [row("a1"), row("a2"), row("a3"), row("b1", reason="file_not_found"),
            row("b2", reason="file_not_found"), row("n1", status="stale", reason=None), row("n2", status="stale", reason=None)]
    labels = [{"id": "a1", "label": "false_drop"}, {"id": "a2", "label": "correct_drop"},
              {"id": "b1", "label": "correct_drop"}]
    res = da.false_drop_rate(rows, labels)
    assert (res["dropped"], res["labeled"], res["false"]) == (7, 3, 1)
    assert res["rate"] == pytest.approx(1 / 3)
    csr = res["by_reason"]["contradicts_shared_resource"]
    assert (csr["dropped"], csr["labeled"], csr["false"], csr["rate"]) == (3, 2, 1, 0.5)
    assert res["by_reason"]["file_not_found"]["rate"] == 0
    assert res["by_reason"][da.NO_REASON]["rate"] is None
    assert da.high_reasons(res) == ["contradicts_shared_resource"]


def test_rate_is_none_without_labels_and_ignores_labels_for_non_dropped_rows():
    rows = [row("a1"), {"id": "live", "status": "captured"}]
    assert da.false_drop_rate(rows, [])["rate"] is None
    res = da.false_drop_rate(rows, [{"id": "live", "label": "false_drop"}])
    assert res["labeled"] == 0 and res["orphans"] == 1


def test_label_matches_by_unique_prefix_and_conflicts_raise():
    entry = row("31d7dc8d-ca08")
    assert da.label_for(entry, [{"id": "31d7dc8d", "label": "false_drop"}])["label"] == "false_drop"
    with pytest.raises(ValueError):
        da.label_for(entry, [{"id": "31d7dc8d", "label": "false_drop"}, {"id": "31d7", "label": "correct_drop"}])
    # an exact id match wins over a prefix match
    both = [{"id": "31d7dc8d", "label": "false_drop"}, {"id": "31d7dc8d-ca08", "label": "correct_drop"}]
    assert da.label_for(entry, both)["label"] == "correct_drop"


def test_prefix_matching_several_dropped_rows_raises_and_exact_or_longer_ids_do_not():
    rows = [row("abcd1111"), row("abcd2222"), row("abcd3333")]
    with pytest.raises(ValueError, match="ambiguous"):
        da.false_drop_rate(rows, [{"id": "abcd", "label": "false_drop"}])
    with pytest.raises(ValueError, match="ambiguous"):
        da.label_for(rows[0], [{"id": "abcd", "label": "false_drop"}], rows)
    res = da.false_drop_rate(rows, [{"id": "abcd1", "label": "false_drop"}])
    assert res["labeled"] == 1 and res["false"] == 1 and res["orphans"] == 0
    # exact id wins even when it is also a prefix of another row
    rows2 = [row("abcd"), row("abcd9999")]
    res = da.false_drop_rate(rows2, [{"id": "abcd", "label": "false_drop"}])
    assert res["labeled"] == 1 and res["orphans"] == 0
    # falsy ids are orphans, never matches
    res = da.false_drop_rate(rows2, [{"id": "", "label": "false_drop"}, {"id": None, "label": "false_drop"}])
    assert res["labeled"] == 0 and res["orphans"] == 2


def test_bad_label_value_is_rejected(tmp_path):
    path = tmp_path / "r.json"
    path.write_text(json.dumps({"labels": [{"id": "a", "label": "maybe"}]}))
    with pytest.raises(ValueError):
        da.load_labels(path)
    assert da.load_labels(tmp_path / "missing.json") == []


RESULTS_FIXTURE = HERE / "fixtures" / "lane-drop-audit-results.json"  # frozen copy: tests never read committed docs/


def test_seeded_results_record_31d7dc8d_as_a_confirmed_false_drop():
    labels = da.load_labels(RESULTS_FIXTURE)
    hits = [e for e in labels if e["id"] == FALSE_ID]
    assert len(hits) == 1 and hits[0]["label"] == da.LABEL_FALSE and hits[0]["labeler"] and hits[0]["note"]


def test_report_states_rate_and_conclusion(tmp_path):
    rows = da.load_rows(HERE / "fixtures" / "learning-31d7dc8d.json")
    assert [entry["id"] for entry in rows] == [FALSE_ID]
    labels = da.load_labels(RESULTS_FIXTURE)
    res = da.false_drop_rate(rows, labels)
    assert res["rate"] == 1.0
    text = da.render_report(rows, labels, da.sample_dropped(rows, 5), res)
    assert "HIGH false-drop rate: contradicts_shared_resource" in text
    assert "1 of 1 labeled drops (100%)" in text
    assert "## Confirmed false drops" in text and "31d7dc8d" in text
    ok = da.render_report([row("a")], [{"id": "a", "label": "correct_drop"}], [row("a")],
                          da.false_drop_rate([row("a")], [{"id": "a", "label": "correct_drop"}]))
    assert "no change needed" in ok


def test_cli_exit_code_and_report_file(tmp_path):
    jl = tmp_path / "l.jsonl"
    jl.write_text(json.dumps(row("a1")) + "\n\n" + json.dumps(row("a2")) + "\n")
    res = tmp_path / "res.json"
    out = tmp_path / "out" / "audit.md"
    res.write_text(json.dumps({"labels": [{"id": "a1", "label": "false_drop"}]}))
    argv = ["--learnings", str(jl), "--results", str(res), "--out", str(out), "--sample", "2"]
    assert da.main(argv) == 2
    assert "HIGH false-drop rate" in out.read_text()
    res.write_text(json.dumps({"labels": [{"id": "a1", "label": "correct_drop"}]}))
    assert da.main(argv) == 0


def test_cli_reports_value_error_on_stderr_and_returns_1(tmp_path, capsys):
    jl = tmp_path / "l.jsonl"
    jl.write_text(json.dumps(row("a1")) + "\n")
    res = tmp_path / "res.json"
    res.write_text(json.dumps({"labels": [{"id": "a1", "label": "maybe"}]}))
    argv = ["--learnings", str(jl), "--results", str(res), "--out", str(tmp_path / "o.md")]
    assert da.main(argv) == 1
    err = capsys.readouterr().err
    assert err.startswith("ERROR: ") and "maybe" in err


# Regression: learning 31d7dc8d was dropped as invalid contradicts_shared_resource (false drop). Its fix omits the optional
# expected_visual_change field, which contracts/check-spec.md permits.

def validator_prompt(monkeypatch, learning):
    seen = []

    def fake(prompt, model=None, stdin=None):
        seen.append(prompt)
        return json.dumps({"id": learning["id"], "verdict": "valid", "reason": "ok", "file_path": "x"})

    monkeypatch.setattr(hr, "call_claude", fake)
    monkeypatch.setattr(hr, "type_paths", lambda slug, t: ["/p/skills/debug/SKILL.md"])
    assert hr.validate(learning)["verdict"] == "valid"
    return seen[0]


def test_contradicts_shared_resource_rule_does_not_fire_on_a_fix_the_resource_permits(monkeypatch):
    learning = json.loads((HERE / "fixtures" / "learning-31d7dc8d.json").read_text())
    prompt = validator_prompt(monkeypatch, learning)
    assert learning["fix"] in prompt and "omit expected_visual_change" in prompt
    step7 = prompt[prompt.index("7. Does the fix contradict a shared managed resource"):prompt.index("\n8. ")]
    flat = " ".join(step7.split())
    assert "A fix the resource permits does not diverge from it" in flat
    assert "dropping an optional field" in flat
    assert "machine-readable schema" in flat
    assert "name the exact resource sentence the fix would violate" in flat
    assert "If you cannot quote one, do not return invalid" in flat
    # The resource really permits the fix: expected_visual_change is an optional Check Spec field.
    spec_md = (SHARED / "contracts" / "check-spec.md").read_text()
    assert re.search(r"\|\s*`expected_visual_change`\s*\|\s*no\s*\|", spec_md)
