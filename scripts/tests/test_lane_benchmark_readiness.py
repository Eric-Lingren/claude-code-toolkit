"""benchmark_readiness: counts and reachable flags on a fixture learnings file. No model call, no writes but --out."""
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

d = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("benchmark_readiness_t", d / "benchmark_readiness.py")
br = importlib.util.module_from_spec(spec)
spec.loader.exec_module(br)


@pytest.fixture(autouse=True)
def _recorded_commits_exist(monkeypatch):
    """The fixture rows name made-up commits; the real lookup is tested in test_lane_admission_gate.py."""
    monkeypatch.setattr(br.admission_gate, "commit_exists", lambda sha: True)


def row(i, skill, **kw):
    r = {"id": i, "improves": skill, "improves_type": "skill", "problem": "p", "lesson": "l"}
    r.update(kw)
    return r


def fixture_rows():
    rows = []
    for n in range(10):  # alpha: 10 applied rows with fix commits
        extra = {"applied_quote": "q"} if n < 4 else {}
        rows.append(row(f"a{n}", "alpha", status="applied", merged_sha=f"sha{n}", **extra))
    rows.append(row("a-inv", "alpha", status="invalid"))  # not usable
    for n in range(3):  # beta (eval.json only): 2 open, 1 unverifiable
        rows.append(row(f"b{n}", "beta", status="captured", dotfiles_sha="d1") if n < 2 else row(f"b{n}", "beta"))
    rows.append(row("g1", "gamma", status="applied", merged_sha="x"))  # no eval, under 10: left out
    rows.append({"id": "ag", "improves": "alpha", "improves_type": "agent", "status": "applied", "merged_sha": "z"})
    return rows


def shared_root(base):
    p = base / "skills" / "improve-skill-benchmarks" / "runs" / "beta"
    p.mkdir(parents=True)
    (p / "eval.json").write_text("{}")
    return base


def test_counts_match_fixture(tmp_path):
    rep = {r["skill"]: r for r in br.build_report(fixture_rows(), shared_root=shared_root(tmp_path))}
    assert set(rep) == {"alpha", "beta"}
    a, b = rep["alpha"], rep["beta"]
    assert a["usable_corrections"] == 10
    assert a["rows_by_status"] == {"applied": 10}
    assert a["applied_with_merged_sha"] == 10 and a["applied_with_applied_quote"] == 4
    assert a["verifiable_groups"] == 10 and a["projected_regression_cases"] == 10 and a["projected_open_cases"] == 0
    assert b["rows_by_status"] == {"captured": 2, "none": 1}
    assert b["verifiable_groups"] == 2 and b["projected_regression_cases"] == 0 and b["projected_open_cases"] == 2


def test_reachable_flags(tmp_path):
    history = [{"skill": "alpha", "corrected": True}] * 5 + [{"skill": "alpha", "downstream_used": True}] * 5
    rep = {r["skill"]: r for r in br.build_report(fixture_rows(), history=history, shared_root=shared_root(tmp_path))}
    a, b = rep["alpha"], rep["beta"]
    assert a["regression_bar_reachable"] and a["calibration_bars_reachable"]
    assert a["known_good_sources"] == 5 and a["known_bad_sources"] == 5
    assert not b["regression_bar_reachable"] and not b["calibration_bars_reachable"]


def test_groups_file_merges_members(tmp_path):
    groups = [{"skill": "alpha", "member_ids": [f"a{n}" for n in range(10)]}]
    rep = {r["skill"]: r for r in br.build_report(fixture_rows(), groups=groups, shared_root=shared_root(tmp_path))}
    assert rep["alpha"]["projected_regression_cases"] == 1
    assert not rep["alpha"]["regression_bar_reachable"]


def test_no_model_call_and_only_out_written(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: calls.append(a))
    src = tmp_path / "in"
    src.mkdir()
    lf = src / "learnings.jsonl"
    lf.write_text("\n".join(json.dumps(r) for r in fixture_rows()) + "\n")
    before = lf.read_text()
    root = shared_root(tmp_path / "root")
    out = tmp_path / "report.txt"
    snap = set(tmp_path.rglob("*"))
    assert br.main([str(lf), "--shared-root", str(root), "--out", str(out)]) == 0
    assert calls == []
    assert lf.read_text() == before
    assert set(tmp_path.rglob("*")) - snap == {out}
    assert "alpha" in out.read_text()
