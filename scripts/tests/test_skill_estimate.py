"""skill_estimate: measured values split by model; unmeasured skill returns probe figure. No real claude."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "learnings-lane"))
import skill_estimate as se  # noqa: E402


def write_log(tmp_path, recs):
    p = tmp_path / "run.log.jsonl"
    p.write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    return p


def rec(skill, sonnet, haiku, ms):
    return {"id": "c", "skill": skill, "duration_ms": ms, "model_usage": {
        "claude-sonnet-4-5": {"inputTokens": sonnet, "outputTokens": 0},
        "claude-haiku-4-5": {"inputTokens": haiku, "outputTokens": 0}}}


def no_probe():
    raise AssertionError("probe must not run when history exists")


def test_history_uses_measured_values_split_by_model(tmp_path):
    log = write_log(tmp_path, [rec("tdd", 1000, 100, 60000), rec("other", 9, 9, 1)])
    d = tmp_path / "b"
    d.mkdir()
    log2 = write_log(d, [rec("tdd", 3000, 300, 180000)])
    est = se.estimate("tdd", [log, log2], probe=no_probe)
    assert est["status"] == "measured" and est["runs"] == 2
    assert est["tokens"]["sonnet"] == 2000 and est["tokens"]["haiku"] == 200
    assert est["minutes"] == 2.0
    assert "sonnet 2000" in se.format_estimate(est)


def test_no_history_is_unmeasured_with_probe_figure(tmp_path):
    log = write_log(tmp_path, [rec("tdd", 1, 1, 1)])
    probe = lambda: {"tokens": {"sonnet": 50, "haiku": 5, "other": 0}, "minutes": 0.1}  # noqa: E731
    est = se.estimate("new-skill", [log, tmp_path / "missing.jsonl"], probe=probe)
    assert est["status"] == "unmeasured"
    assert est["probe"]["tokens"]["sonnet"] == 50
    assert se.format_estimate(est).startswith("unmeasured")


def test_sums_calls_within_a_suite_and_prints_opus_and_missing_minutes(tmp_path):
    r = rec("tdd", 10, 1, 0)
    r["model_usage"]["claude-opus-4"] = {"inputTokens": 7}
    log = write_log(tmp_path, [r, r])
    est = se.estimate("tdd", [log], probe=no_probe)
    assert est["runs"] == 1 and est["tokens"]["sonnet"] == 20 and est["tokens"]["other"] == 14
    line = se.format_estimate(est)
    assert "opus/other 14 tok" in line and "unmeasured" in line and "None" not in line
