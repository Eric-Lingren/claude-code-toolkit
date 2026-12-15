"""lane_close_no_penalty: put a closed lane PR's learnings back to captured, status reset only. Temp dirs only.

Write-back does not count closed PRs or keep a cooldown / processed-PR list, so the script only resets statuses.
"""
import importlib.util
import json
from pathlib import Path

import lane_wb_support as support

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_nopen", lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cnp = _load("lane_close_no_penalty")
wb = _load("lane_writeback")
config = _load("config")

UNIFIED = "unified-learnings.jsonl"
TARGET = "to-seed"


def make(tmp_path, monkeypatch, status="captured"):
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    rows = [{"schema_version": "2", "id": learning_id, "timestamp": "2026-10-01T00:00:00Z", "type": "self",
             "reported_by": "t", "improves": TARGET, "improves_type": "skill",
             "cause": "general_best_practice", "cause_label": None, "problem": "p",
             "why_missed": "w", "lesson": "l", "fix": "f",
             "evidence": [{"source": "transcript", "ref": "r", "quote": "q"}],
             "confidence": "confirmed", "status": status,
             "applied_quote": support.QUOTE}
            for learning_id in ("L1", "L2")]
    (tmp_path / UNIFIED).write_text("".join(json.dumps(learning_row) + "\n" for learning_row in rows))
    support.arm(monkeypatch, wb)


def pr(**kw):
    pr_record = {"number": 143, "state": "CLOSED", "merge_sha": None, "close_comment": "wrong target",
         "head_branch": f"learnings-lane/{TARGET}", "labels": ["learnings-lane"],
         "commit_messages": ["Fix\n\nLearning-Ids: L1, L2\n"]}
    pr_record.update(kw)
    return pr_record


def rows(tmp_path):
    return {learning_row["id"]: learning_row for learning_row in config.read_jsonl(tmp_path / UNIFIED)}


def run(tmp_path, listing=None, number=143, target=TARGET):
    return cnp.close_no_penalty(number, target, learnings_dir=tmp_path,
                                pr_state=lambda: [pr()] if listing is None else listing)


def test_returns_needs_human_review_learnings_to_eligible(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, status="needs-human-review")
    res = run(tmp_path)
    assert res["errors"] == [] and res["returned"] == ["L1", "L2"]
    ledger_rows = rows(tmp_path)
    assert all(row["status"] == "captured" for row in ledger_rows.values())


def test_rejected_learnings_return_to_captured(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, status="rejected")
    assert run(tmp_path)["returned"] == ["L1", "L2"]
    assert all(row["status"] == "captured" for row in rows(tmp_path).values())


def test_captured_learnings_stay_captured(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    res = run(tmp_path)
    assert res["returned"] == []
    assert all(row["status"] == "captured" and "reason" not in row
               for row in rows(tmp_path).values())


def test_applied_learnings_are_left_alone(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, status="applied")
    assert run(tmp_path)["returned"] == []
    assert all(row["status"] == "applied" for row in rows(tmp_path).values())


def test_writes_no_attempts_file(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch, status="needs-human-review")
    run(tmp_path)
    assert not (tmp_path / "lane-target-attempts.json").exists()


def test_later_writeback_over_closed_pr_does_not_penalize(tmp_path, monkeypatch):
    make(tmp_path, monkeypatch)
    run(tmp_path)
    res = wb.writeback(lambda: [], tmp_path)
    assert res["errors"] == []
    assert all(row["status"] == "captured" for row in rows(tmp_path).values())


def test_unknown_pr_exits_nonzero_with_message(tmp_path, monkeypatch, capsys):
    make(tmp_path, monkeypatch, status="needs-human-review")
    before = (tmp_path / UNIFIED).read_text()
    rc = cnp.main(["--pr", "555", "--target", TARGET, "--learnings-dir", str(tmp_path)],
                  pr_state=lambda: [pr()])
    assert rc != 0
    assert "PR 555" in capsys.readouterr().err
    assert (tmp_path / UNIFIED).read_text() == before


def test_unknown_target_exits_nonzero_with_message(tmp_path, monkeypatch, capsys):
    make(tmp_path, monkeypatch, status="needs-human-review")
    before = (tmp_path / UNIFIED).read_text()
    rc = cnp.main(["--pr", "143", "--target", "nope", "--learnings-dir", str(tmp_path)],
                  pr_state=lambda: [pr()])
    assert rc != 0
    assert "nope" in capsys.readouterr().err
    assert (tmp_path / UNIFIED).read_text() == before


def test_open_or_merged_pr_is_refused(tmp_path, monkeypatch, capsys):
    make(tmp_path, monkeypatch)
    rc = cnp.main(["--pr", "143", "--target", TARGET, "--learnings-dir", str(tmp_path)],
                  pr_state=lambda: [pr(state="OPEN")])
    assert rc != 0 and "closed" in capsys.readouterr().err


def test_cli_prints_the_count_of_returned_learnings(tmp_path, monkeypatch, capsys):
    make(tmp_path, monkeypatch, status="needs-human-review")
    rc = cnp.main(["--pr", "143", "--target", TARGET, "--learnings-dir", str(tmp_path)],
                  pr_state=lambda: [pr()])
    assert rc == 0 and "2 learning(s) returned to eligible" in capsys.readouterr().out


# ---- the gh listing this tool owns (lane_writeback no longer lists PRs) ----

def test_gh_pr_state_trusts_prefix_and_owner(monkeypatch):
    def comment(body, assoc):
        return {"body": body, "authorAssociation": assoc}
    data = [
        {"number": 1, "state": "CLOSED", "headRefName": "learnings-lane/x", "commits": [],
         "comments": [comment("owner says no", "OWNER"), comment("stranger spam", "NONE")]},
        {"number": 2, "state": "CLOSED", "headRefName": "evil/branch", "commits": [],
         "comments": [comment("x", "OWNER")]},
        {"number": 3, "state": "CLOSED", "headRefName": "learnings-lane/y", "commits": [],
         "comments": [comment("stranger only", "NONE")]},
        {"number": 4, "state": "CLOSED", "headRefName": "learnings-lane/z", "commits": [],
         "isCrossRepository": True, "comments": [comment("x", "OWNER")]},
    ]

    class FakeRunResult:
        stdout = json.dumps(data)
    monkeypatch.setattr(cnp.subprocess, "run", lambda *args, **kwargs: FakeRunResult())
    out = cnp.gh_pr_state()
    assert [pr_state["number"] for pr_state in out] == [1, 3]
    assert out[0]["close_comment"] == "owner says no"
    assert out[1]["close_comment"] == ""


def test_gh_pr_state_requests_url_and_maps_commits(monkeypatch):
    seen = {}
    data = [{"number": 4, "state": "MERGED", "headRefName": "learnings-lane/a", "comments": [], "labels": [],
             "url": "https://example/pull/4", "mergeCommit": {"oid": "deadbeef"},
             "commits": [{"oid": "c1", "messageHeadline": "Head", "messageBody": "Learning-Ids: L1"}]}]

    class FakeRunResult:
        stdout = json.dumps(data)

    def run(cmd, **kwargs):
        seen["cmd"] = cmd
        return FakeRunResult()
    monkeypatch.setattr(cnp.subprocess, "run", run)
    out = cnp.gh_pr_state()
    assert "url" in seen["cmd"][seen["cmd"].index("--json") + 1].split(",")
    assert out[0]["url"] == "https://example/pull/4" and out[0]["merge_sha"] == "deadbeef"
    assert out[0]["commit_messages"] == ["Head\n\nLearning-Ids: L1"]


def test_trailer_parsing():
    assert wb.trailer_ids(["a\n\nLearning-Ids: x, y z\nLearning-Ids: y,w", "nothing"]) == ["x", "y", "z", "w"]
