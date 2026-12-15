import importlib.util
import json
from pathlib import Path

import lane_wb_support as support

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


wb = _load("lane_writeback")
config = _load("config")


def _row(lid, **extra):
    return {"schema_version": "2", "id": lid, "timestamp": "2026-10-01T00:00:00Z", "type": "self",
            "reported_by": "t", "improves": "skill-x", "improves_type": "skill",
            "cause": "general_best_practice", "cause_label": None, "problem": "p", "why_missed": "w",
            "lesson": "l", "fix": "f", "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
            "confidence": "confirmed", "status": "applied", "merged_sha": "abc1234", "applied_quote": support.QUOTE,
            **extra}


def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    (tmp_path / "unified-learnings.jsonl").write_text(
        "\n".join(json.dumps(_row(i, merged_sha=sha)) for i, sha in (("L1", "aaa1111"), ("L2", "bbb2222"))) + "\n")
    support.arm(monkeypatch, wb)


def _rows(tmp_path):
    return {r["id"]: r for r in config.read_jsonl(tmp_path / "unified-learnings.jsonl")}


def _changes():
    return [support.change(ids=("L1",), sha="aaa1111", change_id="chg-1"),
            support.change(ids=("L2",), sha="bbb2222", change_id="chg-2")]


def test_reverted_apply_marks_rows_needs_human_review(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    res = wb.writeback(lambda: _changes(), tmp_path, reverted={"chg-1"})
    assert not res["errors"], res
    assert res["reverted"] == ["L1"]
    got = _rows(tmp_path)["L1"]
    assert got["status"] == "needs-human-review"
    assert got["reason"] == "change reverted"


def test_unrelated_rows_untouched(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    wb.writeback(lambda: _changes(), tmp_path, reverted={"chg-1"})
    got = _rows(tmp_path)["L2"]
    assert got["status"] == "applied" and "reason" not in got


def test_revert_record_in_records_dir_detected(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    recs = tmp_path / "recs"
    recs.mkdir()
    (recs / "chg-1.json").write_text(json.dumps(
        {"change_id": "chg-1", "lane": "learnings", "merged_sha": "aaa1111", "merged_at": "1",
         "source_refs": ["L1"], "touched_paths": [support.FILE]}))
    (recs / "chg-9.json").write_text(json.dumps(
        {"change_id": "chg-9", "lane": "other", "merged_sha": "ccc333", "merged_at": "2",
         "source_refs": ["branch:revert/chg-1"]}))
    res = wb.writeback(learnings_dir=tmp_path, records_dir=recs)
    assert res["reverted"] == ["L1"]
    assert _rows(tmp_path)["L1"]["status"] == "needs-human-review"


def test_reapplied_row_not_reverted_by_older_revert(tmp_path, monkeypatch):
    """L1 reverted with chg-1, reset to captured, re-applied by chg-3: the old revert must not flip it back."""
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    row = _row("L1", status="captured")
    del row["merged_sha"]
    (tmp_path / "unified-learnings.jsonl").write_text(json.dumps(row) + "\n")
    support.arm(monkeypatch, wb)
    changes = [support.change(ids=("L1",), sha="aaa1111", change_id="chg-1"),
               support.change(ids=("L1",), sha="ccc3333", change_id="chg-3")]
    for _ in range(2):  # same run records the new merge; the next run must stay put too
        res = wb.writeback(lambda: changes, tmp_path, reverted={"chg-1"})
        assert not res["errors"], res
        assert "reverted" not in res
        got = _rows(tmp_path)["L1"]
        assert got["status"] == "applied" and got["merged_sha"] == "ccc3333"


def test_row_with_other_merge_sha_not_reverted(tmp_path, monkeypatch):
    """Row applied at a different merge sha than the reverted change is left alone."""
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    (tmp_path / "unified-learnings.jsonl").write_text(json.dumps(_row("L1", merged_sha="fff9999")) + "\n")
    support.arm(monkeypatch, wb)
    res = wb.writeback(lambda: [support.change(ids=("L1",), sha="aaa111", change_id="chg-1")], tmp_path,
                       reverted={"chg-1"})
    assert "reverted" not in res
    assert _rows(tmp_path)["L1"]["status"] == "applied"


PR161_SQUASH = "cbf14a4fd20e8d837666477740a2fe47cc2a3d8d"


def test_reverting_pr161_marks_rows_repointed_to_its_apply_commits(tmp_path, monkeypatch):
    """repoint_pr161.py moved the rows off the squash sha; reverting chg-cbf14a4fd20e must still mark them."""
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    shas = {f"L{n}": prefix + "0" * 32 for n, prefix in enumerate(("e3251586", "8959fa46", "49cb8eaf", "792e60c2"))}
    shas["squash"] = PR161_SQUASH  # not repointed yet
    shas["other"] = "fff9999" + "0" * 33  # merged by something else
    (tmp_path / "unified-learnings.jsonl").write_text(
        "".join(json.dumps(_row(lid, merged_sha=sha)) + "\n" for lid, sha in shas.items()))
    support.arm(monkeypatch, wb)
    res = wb.writeback(lambda: [support.change(ids=tuple(shas), sha=PR161_SQUASH, change_id="chg-cbf14a4fd20e")],
                       tmp_path, reverted={"chg-cbf14a4fd20e"})
    assert not res["errors"], res
    assert res["reverted"] == ["L0", "L1", "L2", "L3", "squash"]
    assert _rows(tmp_path)["other"]["status"] == "applied"


def test_pr161_apply_commits_do_not_match_another_change(tmp_path, monkeypatch):
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    (tmp_path / "unified-learnings.jsonl").write_text(json.dumps(_row("L1", merged_sha="e3251586" + "0" * 32)) + "\n")
    support.arm(monkeypatch, wb)
    res = wb.writeback(lambda: [support.change(ids=("L1",), sha="aaa1111", change_id="chg-1")], tmp_path,
                       reverted={"chg-1"})
    assert "reverted" not in res


def test_later_change_naming_other_id_does_not_shield_row(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    res = wb.writeback(lambda: _changes(), tmp_path, reverted={"chg-1"})
    assert res["reverted"] == ["L1"]


def test_revert_rule_is_lane_status_rule():
    status = _load("lane_status")
    assert wb.lane_status.reverted_change_ids([{"source_refs": ["branch:revert/x"]}]) == {"x"}
    assert status.reverted_change_ids([{"source_refs": ["branch:revert/x"]}]) == {"x"}
    src = (lane_dir / "lane_writeback.py").read_text()
    assert 'startswith("branch:revert/")' not in src
