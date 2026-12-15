"""Mistake grouping: grouper, independent checker, split and re-check, join existing, invalid/stale rows, summary. No model is called."""
import importlib.util
import json
from pathlib import Path

import pytest

d = Path(__file__).resolve().parent.parent / "learnings-lane"


def load(name):
    spec = importlib.util.spec_from_file_location(name + "_t", d / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


mg = load("mistake_grouping")
cfg = load("config")


def row(i, status="captured", **kw):
    r = {"id": i, "status": status, "problem": f"problem {i}", "why_missed": "w", "lesson": f"lesson {i}", "fix": f"fix {i}"}
    r.update(kw)
    return r


def grp(ids, mistake="m", trigger="t", group_id=None):
    return {"group_id": group_id, "mistake": mistake, "trigger": trigger, "member_ids": list(ids)}


class Stub:
    """Returns scripted answers in order, repeating the last; records every request."""

    def __init__(self, *outs):
        self.outs, self.calls = list(outs), []

    def __call__(self, req):
        self.calls.append(json.loads(json.dumps(req)))
        return self.outs[min(len(self.calls), len(self.outs)) - 1]


OK = {"ok": True, "reason": "same", "different": []}


def reject(a, b):
    return {"ok": False, "reason": "two mistakes", "different": [[a, b]]}


class ByMembers:
    """Checker that rejects any group whose members include both of a pair; records requests."""

    def __init__(self, *pairs):
        self.pairs, self.calls = pairs, []

    def __call__(self, req):
        self.calls.append(req)
        ids = {m["id"] for m in req["members"]}
        for a, b in self.pairs:
            if a in ids and b in ids:
                return reject(a, b)
        return OK


def by_id(result):
    return {g["group_id"]: g for g in result["groups"]}


# --- every group lists all member ids ------------------------------------------

def test_every_group_lists_all_member_ids():
    rows = [row("a"), row("b"), row("c"), row("d")]
    grouper = Stub({"groups": [grp(["a", "c"], "m1", "t1"), grp(["b"], "m2", "t2"), grp(["d"], "m3", "t3")]})
    out = mg.group_skill("alpha", rows, grouper, Stub(OK))
    listed = [i for g in out["groups"] for i in g["member_ids"]]
    assert sorted(listed) == ["a", "b", "c", "d"] and len(listed) == len(set(listed))
    assert [g["member_ids"] for g in out["groups"]] == [["a", "c"], ["b"], ["d"]]
    assert all(g["group_id"] for g in out["groups"]) and len({g["group_id"] for g in out["groups"]}) == 3


def test_grouper_that_drops_or_invents_an_id_is_fed_the_error_then_raises():
    rows = [row("a"), row("b")]
    bad = {"groups": [grp(["a", "zzz"])]}
    grouper = Stub(bad)
    with pytest.raises(mg.MistakeGroupingError):
        mg.group_skill("alpha", rows, grouper, Stub(OK))
    assert len(grouper.calls) == mg.GROUP_ATTEMPTS
    assert "errors" in grouper.calls[1] and any("b" in e for e in grouper.calls[1]["errors"])


def test_grouper_resend_can_recover():
    rows = [row("a"), row("b")]
    grouper = Stub({"groups": [grp(["a"])]}, {"groups": [grp(["a", "b"])]})
    out = mg.group_skill("alpha", rows, grouper, Stub(OK))
    assert out["groups"][0]["member_ids"] == ["a", "b"]


# --- checker rejection: split, then re-check before accept ----------------------

def test_rejected_group_is_split_and_rechecked_before_it_is_accepted():
    rows = [row("a"), row("b"), row("c")]
    split = {"groups": [grp(["a", "c"], "m1", "t1"), grp(["b"], "m2", "t2")]}
    grouper = Stub({"groups": [grp(["a", "b", "c"], "lumped", "t")]}, split)
    checker = ByMembers(("a", "b"))
    out = mg.group_skill("alpha", rows, grouper, checker)
    # first call checks the lumped group, then the split halves are checked (the singleton needs no call)
    checked = [sorted(m["id"] for m in c["members"]) for c in checker.calls]
    assert checked == [["a", "b", "c"], ["a", "c"]]
    assert "split_of" in grouper.calls[1] and [x["id"] for x in grouper.calls[1]["learnings"]] == ["a", "b", "c"]
    assert [g["member_ids"] for g in out["groups"]] == [["a", "c"], ["b"]]
    assert all("lumped" != g["mistake"] for g in out["groups"])


def test_split_that_is_still_rejected_is_split_again():
    rows = [row("a"), row("b"), row("c")]
    grouper = Stub({"groups": [grp(["a", "b", "c"])]},
                   {"groups": [grp(["a", "b"]), grp(["c"])]},
                   {"groups": [grp(["a"]), grp(["b"])]})
    checker = ByMembers(("a", "b"))
    out = mg.group_skill("alpha", rows, grouper, checker)
    assert sorted(g["member_ids"] for g in out["groups"]) == [["a"], ["b"], ["c"]]
    assert len(grouper.calls) == 3


def test_split_with_no_progress_falls_back_to_singletons():
    rows = [row("a"), row("b")]
    grouper = Stub({"groups": [grp(["a", "b"])]})  # splitter keeps returning one group
    out = mg.group_skill("alpha", rows, grouper, ByMembers(("a", "b")))
    assert sorted(g["member_ids"] for g in out["groups"]) == [["a"], ["b"]]


def test_split_the_grouper_cannot_answer_validly_falls_back_to_singletons():
    rows = [row("a"), row("b")]
    grouper = Stub({"groups": [grp(["a", "b"])]}, {})  # first call groups, every split answer is unusable
    out = mg.group_skill("alpha", rows, grouper, ByMembers(("a", "b")))
    assert sorted(g["member_ids"] for g in out["groups"]) == [["a"], ["b"]]


def test_a_group_the_checker_never_accepts_is_never_emitted_whole():
    rows = [row("a"), row("b"), row("c")]
    always_reject = Stub({"ok": False, "reason": "x", "different": [["a", "b"]]})
    grouper = Stub({"groups": [grp(["a", "b", "c"])]}, {"groups": [grp(["a", "b", "c"])]})
    out = mg.group_skill("alpha", rows, grouper, always_reject)
    assert all(len(g["member_ids"]) == 1 for g in out["groups"])
    assert sorted(i for g in out["groups"] for i in g["member_ids"]) == ["a", "b", "c"]


def test_malformed_checker_verdict_is_a_rejection_not_an_accept():
    rows = [row("a"), row("b")]
    grouper = Stub({"groups": [grp(["a", "b"])]}, {"groups": [grp(["a"]), grp(["b"])]})
    out = mg.group_skill("alpha", rows, grouper, Stub({}))
    assert sorted(g["member_ids"] for g in out["groups"]) == [["a"], ["b"]]


def test_checker_request_carries_group_and_member_text_but_not_grouper_reasoning():
    rows = [row("a", problem="P-a"), row("b")]
    checker = Stub(OK)
    mg.group_skill("alpha", rows, Stub({"groups": [grp(["a", "b"], "the mistake", "the trigger")]}), checker)
    req = checker.calls[0]
    assert req["skill"] == "alpha" and req["group"]["mistake"] == "the mistake"
    assert {m["id"]: m["problem"] for m in req["members"]}["a"] == "P-a"


# --- new capture joins an existing group ----------------------------------------

def existing():
    return [{"group_id": "MG-001", "mistake": "m", "trigger": "t", "member_ids": ["a", "b"]},
            {"group_id": "MG-002", "mistake": "m2", "trigger": "t2", "member_ids": ["c"]}]


def test_new_capture_matching_existing_group_joins_it_and_adds_no_group():
    rows = [row("a"), row("b"), row("c"), row("n")]
    grouper = Stub({"groups": [grp(["n"], group_id="MG-001")]})
    out = mg.group_skill("alpha", rows, grouper, Stub(OK), existing_groups=existing())
    assert len(out["groups"]) == 2 and out["new_group_ids"] == []
    assert by_id(out)["MG-001"]["member_ids"] == ["a", "b", "n"]
    assert by_id(out)["MG-002"]["member_ids"] == ["c"]
    assert out["joined"] == {"MG-001": ["n"]}
    # only the new row went to the grouper, with the existing groups for matching
    assert [x["id"] for x in grouper.calls[0]["learnings"]] == ["n"]
    assert [g["group_id"] for g in grouper.calls[0]["existing_groups"]] == ["MG-001", "MG-002"]


def test_new_capture_that_matches_nothing_opens_one_new_group():
    rows = [row("a"), row("b"), row("c"), row("n")]
    out = mg.group_skill("alpha", rows, Stub({"groups": [grp(["n"], "nm", "nt")]}), Stub(OK), existing_groups=existing())
    assert len(out["groups"]) == 3 and out["new_group_ids"] == ["MG-003"]
    assert by_id(out)["MG-003"]["member_ids"] == ["n"]


def test_no_new_rows_means_no_model_call():
    grouper, checker = Stub(), Stub()
    out = mg.group_skill("alpha", [row("a"), row("b"), row("c")], grouper, checker, existing_groups=existing())
    assert grouper.calls == [] and checker.calls == [] 
    assert [(g["group_id"], g["member_ids"]) for g in out["groups"]] == [(g["group_id"], g["member_ids"]) for g in existing()]


def test_join_naming_an_unknown_existing_group_is_an_error():
    rows = [row("a"), row("b"), row("c"), row("n")]
    grouper = Stub({"groups": [grp(["n"], group_id="MG-999")]})
    with pytest.raises(mg.MistakeGroupingError):
        mg.group_skill("alpha", rows, grouper, Stub(OK), existing_groups=existing())


def test_joined_group_is_rechecked_and_a_rejected_join_is_split_keeping_the_id_on_the_old_core():
    rows = [row("a"), row("b"), row("c"), row("n")]
    grouper = Stub({"groups": [grp(["n"], group_id="MG-001")]},
                   {"groups": [grp(["a", "b"]), grp(["n"])]})
    out = mg.group_skill("alpha", rows, grouper, ByMembers(("a", "n")), existing_groups=existing())
    g = by_id(out)
    assert g["MG-001"]["member_ids"] == ["a", "b"]
    assert g["MG-002"]["member_ids"] == ["c"]
    assert out["new_group_ids"] == ["MG-003"] and g["MG-003"]["member_ids"] == ["n"]


def test_singleton_fallback_keeps_the_old_id_on_one_prior_member():
    rows = [row("a"), row("b"), row("c"), row("n")]
    grouper = Stub({"groups": [grp(["n"], group_id="MG-001")]}, {"groups": [grp(["a", "b", "n"])]})  # split makes no progress
    out = mg.group_skill("alpha", rows, grouper, ByMembers(("a", "n"), ("a", "b")), existing_groups=existing())
    g = by_id(out)
    assert "MG-001" in g and g["MG-001"]["member_ids"] in (["a"], ["b"])
    assert g["MG-002"]["member_ids"] == ["c"]
    assert out["new_group_ids"] == ["MG-003", "MG-004"] and len(out["groups"]) == 4


def test_round_limit_singletons_keep_the_old_id(monkeypatch):
    monkeypatch.setattr(mg, "SPLIT_ROUNDS", 0)
    rows = [row("a"), row("b"), row("c"), row("n")]
    grouper = Stub({"groups": [grp(["n"], group_id="MG-001")]})
    checker = Stub({"ok": False, "reason": "x", "different": [["a", "b"]]})
    out = mg.group_skill("alpha", rows, grouper, checker, existing_groups=existing())
    g = by_id(out)
    assert "MG-001" in g and g["MG-001"]["member_ids"] in (["a"], ["b"])
    assert "MG-002" in g


# --- invalid dropped, stale kept ------------------------------------------------

def test_invalid_rows_are_dropped_and_stale_rows_are_kept_as_regression_cases():
    rows = [row("a"), row("inv", status="invalid"), row("old", status="stale"), row("old2", status="stale")]
    grouper = Stub({"groups": [grp(["a"], "m1", "t1"), grp(["old", "old2"], "m2", "t2")]})
    out = mg.group_skill("alpha", rows, grouper, Stub(OK))
    assert [x["id"] for x in grouper.calls[0]["learnings"]] == ["a", "old", "old2"]  # invalid never reaches the model
    assert out["dropped"] == [{"id": "inv", "status": "invalid"}]
    listed = [i for g in out["groups"] for i in g["member_ids"]]
    assert "inv" not in listed and {"old", "old2"} <= set(listed)
    g = out["groups"][1]
    assert g["stale_ids"] == ["old", "old2"] and g["regression_only"] is True
    assert out["groups"][0]["regression_only"] is False and out["groups"][0]["stale_ids"] == []


def test_mixed_group_keeps_stale_ids_but_is_not_regression_only():
    rows = [row("a"), row("old", status="stale")]
    out = mg.group_skill("alpha", rows, Stub({"groups": [grp(["a", "old"])]}), Stub(OK))
    assert out["groups"][0]["stale_ids"] == ["old"] and out["groups"][0]["regression_only"] is False


def test_all_invalid_makes_no_model_call():
    grouper = Stub()
    out = mg.group_skill("alpha", [row("x", status="invalid")], grouper, Stub(OK))
    assert grouper.calls == [] and out["groups"] == [] and out["dropped"] == [{"id": "x", "status": "invalid"}]


# --- summary view ---------------------------------------------------------------

def test_summary_view_shows_groups_sizes_and_one_example_each():
    rows = [row("a", problem="Skipped lint"), row("b"), row("old", status="stale", problem="Old thing"), row("inv", status="invalid")]
    grouper = Stub({"groups": [grp(["a", "b"], "Skips lint", "before commit"), grp(["old"], "Old mistake", "on merge")]})
    out = mg.group_skill("alpha", rows, grouper, Stub(OK))
    text = mg.summary_view(out)
    lines = text.splitlines()
    assert "alpha" in lines[0] and "2 groups" in lines[0] and "3 learnings" in lines[0] and "1 dropped" in lines[0]
    assert "size 2" in text and "Skips lint" in text and "before commit" in text and "Skipped lint" in text
    assert "size 1" in text and "regression" in text and "Old thing" in text
    assert len(lines) == 3  # header plus one line per group


def test_summary_view_prefers_a_non_stale_example():
    rows = [row("old", status="stale", problem="OLD"), row("a", problem="LIVE")]
    out = mg.group_skill("alpha", rows, Stub({"groups": [grp(["old", "a"])]}), Stub(OK))
    assert "LIVE" in mg.summary_view(out) and "OLD" not in mg.summary_view(out)


# --- events, prompts, config, agent ---------------------------------------------

def test_events_log_rejection_split_and_join(tmp_path):
    ev = tmp_path / "ev.jsonl"
    rows = [row("a"), row("b"), row("c")]
    grouper = Stub({"groups": [grp(["a", "b", "c"])]}, {"groups": [grp(["a", "c"]), grp(["b"])]})
    mg.group_skill("alpha", rows, grouper, ByMembers(("a", "b")), events=ev)
    kinds = [json.loads(line)["event"] for line in ev.read_text().splitlines()]
    assert "mistake_group_rejected" in kinds and "mistake_group_split" in kinds


def test_prompts_and_agent_files_exist_and_models_are_pinned():
    assert mg.GROUPER_PROMPT.is_file() and mg.CHECKER_PROMPT.is_file()
    assert "DIFFERENT mistakes" in mg.CHECKER_PROMPT.read_text()
    assert cfg.MISTAKE_GROUPER_MODEL and cfg.MISTAKE_CHECKER_MODEL
    agent = d.parent.parent / "agents" / "learning" / "learnings-mistake-checker.md"
    assert "mistake_checker_prompt.md" in agent.read_text()
