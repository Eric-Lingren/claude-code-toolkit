"""Below 10 corrections a learning applies without a test case; crossing 10 backfills cases from every correction.
No model runs: the drafter and the gate runner are stubs."""
import json

import pytest

from test_lane_interactive_run import load_ir, row
from test_lane_interactive_run_test_case import GOOD, make_shared


def corrections(skill, n, **extra):
    return [dict(row(f"C{i}", improves=skill), improves_type="skill", timestamp=f"2026-01-{i + 1:02d}", **extra)
            for i in range(n)]


def test_eligible_is_none_below_ten_and_no_case_is_drafted(tmp_path):
    ec = load_ir().eval_case
    repo, _, _ = make_shared(tmp_path)
    assert ec.eligible("to-seed", repo, rows=corrections("to-seed", 9), prior=[]) is None
    # invalid rows do not count toward the line
    rows = corrections("to-seed", 10)
    rows[0]["status"] = "invalid"
    assert ec.eligible("to-seed", repo, rows=rows, prior=[]) is None


def test_eligible_returns_the_path_and_the_drafted_case_validates(tmp_path):
    ec = load_ir().eval_case
    repo, _, eval_file = make_shared(tmp_path)
    assert ec.eligible("to-seed", repo, rows=corrections("to-seed", 10), prior=[]) == eval_file
    assert ec.eligible("to-seed", repo, rows=[], prior=["to-seed"]) == eval_file  # one way
    doc = json.loads(eval_file.read_text())
    case, reason = ec.parse_draft(json.dumps(GOOD), doc, [row("L1", improves="to-seed")])
    assert reason is None
    assert case["scenario"]["source_id"] == "L1" and isinstance(case["scenario"]["held_out"], bool)


def test_crossing_ten_backfills_already_applied_corrections():
    ec = load_ir().eval_case
    bf = ec.load_module("eval_backfill", ec.HERE / "eval_backfill.py")
    nine = corrections("s", 9, status="applied", merged_sha="abc")
    drafted, refs = [], []

    def draft(r, doc):
        drafted.append(r["id"])
        return {"scenario": {"name": r["id"].lower()}, "assertions": []}

    def runner(case, ref):
        refs.append(ref)
        return not ref.endswith("^")  # fails before the fix, passes after

    assert bf.backfill("s", nine, draft, runner) == {"eligible": False, "cases": [], "results": []}
    assert not drafted
    ten = nine + corrections("s", 10, status="applied", merged_sha="abc")[9:]
    out = bf.backfill("s", ten, draft, runner)
    assert out["eligible"] and len(out["cases"]) == 10 and len(drafted) == 10
    assert "abc^" in refs and "abc" in refs  # applied rows are checked against the commit before their fix
