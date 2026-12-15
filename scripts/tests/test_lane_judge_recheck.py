"""judge_recheck: drop broken calibration entries with a logged reason, rerun only the judge check. No model is called."""
import importlib.util
import json
from pathlib import Path

import pytest

d = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("judge_recheck_t", d / "judge_recheck.py")
jr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(jr)

CAL = {"known_bad": [{"id": "b1", "input": "i", "output": "bad", "assertion": "a"}],
       "known_good": [{"id": "g1", "input": "i", "output": "good", "assertion": "a"},
                      {"id": "g2", "input": "i", "output": "[code omitted]", "assertion": "a"}]}


@pytest.fixture
def runs(tmp_path):
    (tmp_path / "calibration.json").write_text(json.dumps(CAL))
    return tmp_path


def test_drop_removes_entries_and_logs_each_with_its_reason(runs):
    out = jr.drop(runs, ["g2"], "scrubber erased the checked snippet", now="2026-12-03T00:00:00Z")
    assert [x["id"] for x in out] == ["g2"]
    cal = json.loads((runs / "calibration.json").read_text())
    assert [e["id"] for e in cal["known_good"]] == ["g1"] and len(cal["known_bad"]) == 1
    (line,) = (runs / jr.DROPPED_FILE).read_text().splitlines()
    rec = json.loads(line)
    assert rec["reason"] == "scrubber erased the checked snippet" and rec["entry"]["output"] == "[code omitted]"


def test_drop_of_an_unknown_id_or_without_a_reason_writes_nothing(runs):
    before = (runs / "calibration.json").read_text()
    with pytest.raises(jr.RecheckError, match="not in the calibration set: nope"):
        jr.drop(runs, ["g2", "nope"], "x")
    with pytest.raises(jr.RecheckError, match="reason"):
        jr.drop(runs, ["g2"], " ")
    assert (runs / "calibration.json").read_text() == before and not (runs / jr.DROPPED_FILE).exists()


def test_recheck_records_trust_from_the_judge(runs):
    jr.drop(runs, ["g2"], "broken")
    out = jr.recheck(runs, "rebuild", judge=lambda i, o, a: o == "good")
    assert out["trusted"] is True and out["checked"] == 2
    assert json.loads((runs / "judge_trust.json").read_text())["trusted"] is True


def test_cli_recheck_exits_4_when_untrusted(runs, monkeypatch, capsys):
    monkeypatch.setattr(jr, "real_judge", lambda: (lambda i, o, a: True))
    assert jr.main(["recheck", str(runs)]) == 4
    assert json.loads(capsys.readouterr().out)["trusted"] is False


def test_tool_scan_flags_tool_checks_and_narrated_tool_calls_in_both_sets():
    cal = {"known_bad": [{"id": "b1", "output": "Bash: rm x", "assertion": "The plan names each slice."},
                         {"id": "b2", "output": "A plan.", "assertion": "The plan names each slice."}],
           "known_good": [{"id": "g1", "output": "Done.", "assertion": "Files are written with the Write tool."},
                          {"id": "g2", "output": "A search by name found test_post_x.", "assertion": "Claim not taken as fact."},
                          {"id": "g3", "output": "Two code tasks.", "assertion": "The item becomes two code tasks."}]}
    assert [(i, w) for i, w, _ in jr.tool_dependent(cal)] == [("b1", "known_bad"), ("g1", "known_good"), ("g2", "known_good")]
