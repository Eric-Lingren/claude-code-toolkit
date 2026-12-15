"""backfill_correction_kinds: temp learnings file, stubbed model. No real model is called."""
import importlib.util
import json
import stat
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "learnings-lane" / "backfill_correction_kinds.py"


def load():
    spec = importlib.util.spec_from_file_location("backfill_correction_kinds_t", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bck = load()


def uid(n):
    return f"{n:08d}-2222-4333-8444-555555555555"


def row(n, problem, **extra):
    return {
        "schema_version": "2", "id": uid(n), "timestamp": "2026-11-04T12:00:00Z", "type": "self",
        "reported_by": "debug", "improves": "debug", "improves_type": "skill", "cause": "general_best_practice",
        "cause_label": None, "problem": problem, "why_missed": "Not in SKILL.md.", "lesson": "Do Y.", "fix": None,
        "evidence": [{"source": "transcript", "ref": "/tmp/t.md", "quote": "do Y"}], "confidence": "confirmed",
        **extra,
    }


FABRICATED_ABSENT = row(1, "Fabricated a quote.")                                # the word match would say grounding
VAGUE_UNSORTED = row(2, "The wording was vague.", correction_kind="unsorted")    # the word match would say clarity
MODEL_ABSENT = row(3, "Zzz qqq.")
MODEL_UNSORTED = row(4, "Qqq zzz.", correction_kind="unsorted")
MODEL_FAILS = row(5, "Boom zzz.")
MODEL_UNSURE = row(6, "Hmm zzz.")
HAS_KIND = row(7, "Fabricated again.", correction_kind="scope")
ALL_ROWS = [FABRICATED_ABSENT, VAGUE_UNSORTED, MODEL_ABSENT, MODEL_UNSORTED, MODEL_FAILS, MODEL_UNSURE, HAS_KIND]


def write_rows(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.fixture(autouse=True)
def learnings(tmp_path, monkeypatch):
    """Every test runs against a temp learnings dir, so update-learning.py can never reach the repo's file."""
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    monkeypatch.setenv("CLAUDE_BIN", str(tmp_path / "no-claude"))
    monkeypatch.delenv("LANE_COST_FILE", raising=False)
    path = tmp_path / "unified-learnings.jsonl"
    write_rows(path, ALL_ROWS)
    return path


@pytest.fixture
def seen(monkeypatch):
    """Stub the model; returns the ids it was asked about."""
    ids = []

    def matcher(request):
        row_id = request["learning"]["id"]
        ids.append(row_id)
        if row_id == uid(5):
            raise RuntimeError("claude exploded")
        if row_id == uid(6):
            return {"kind": "unsorted", "reason": "no kind fits"}
        return {"kind": "accuracy", "reason": "states a wrong thing"}

    monkeypatch.setattr(bck, "make_matcher", lambda: matcher)
    return ids


def propose(tmp_path):
    out = tmp_path / "proposal.json"
    assert bck.main(["propose", "--out", str(out)]) == 0
    return out


def summary_of(tmp_path):
    return (tmp_path / "proposal.json.summary.txt").read_text()


def test_every_row_missing_a_kind_goes_to_the_model_even_when_a_word_matches(tmp_path, seen):
    data = json.loads(propose(tmp_path).read_text())
    assert seen == [uid(1), uid(2), uid(3), uid(4), uid(5), uid(6)]
    assert "word_match" not in data
    assert {e["id"]: e["kind"] for e in data["model_picks"]} == {n: "accuracy" for n in map(uid, range(1, 5))}
    assert {e["id"]: e["kind"] for e in data["unplaced"]} == {uid(5): None, uid(6): None}


def test_propose_leaves_the_learnings_file_byte_identical(tmp_path, seen, learnings):
    before = learnings.read_bytes()
    propose(tmp_path)
    assert learnings.read_bytes() == before


def test_summary_lists_model_picks_then_unplaced(tmp_path, seen, capsys):
    out = propose(tmp_path)
    summary = summary_of(tmp_path)
    assert summary in capsys.readouterr().out
    assert "Word-match" not in summary
    model = summary.index("Model picks (4)")
    unplaced = summary.index("Not placed (2)")
    assert model < unplaced
    assert "accuracy: 4" in summary[model:unplaced] and "Fabricated a quote." in summary[model:unplaced]
    tail = summary[unplaced:]
    assert uid(5) in tail and "claude exploded" in tail and uid(6) in tail and "no kind fits" in tail
    assert str(out) in summary


def test_summary_lists_every_unplaced_row_but_only_a_few_examples_per_kind(tmp_path, learnings, monkeypatch):
    rows = [row(n, f"Fabricated item {n}.") for n in range(1, 6)] + [row(n, f"Zzz {n}.") for n in range(11, 16)]
    write_rows(learnings, rows)
    monkeypatch.setattr(bck, "make_matcher", lambda: lambda request: {
        "kind": "grounding" if request["learning"]["problem"].startswith("Fabricated") else "not-a-kind"})
    propose(tmp_path)
    summary = summary_of(tmp_path)
    assert "grounding: 5" in summary
    assert summary.count("Fabricated item") == bck.config.CORRECTION_KIND_EXAMPLES
    assert all(uid(n) in summary for n in range(11, 16))


def test_out_must_not_be_the_learnings_file(seen, learnings):
    before = learnings.read_bytes()
    assert bck.main(["propose", "--out", str(learnings)]) == 1
    assert learnings.read_bytes() == before and seen == []


def test_summary_must_not_be_the_out_file(tmp_path, seen, capsys):
    out = tmp_path / "proposal.json"
    assert bck.main(["propose", "--out", str(out), "--summary", str(out)]) == 1
    assert "must be different files" in capsys.readouterr().err
    assert seen == [] and not out.exists()


def test_a_missing_out_directory_is_made_so_paid_picks_are_not_lost(tmp_path, seen):
    out = tmp_path / "new" / "dir" / "proposal.json"
    assert bck.main(["propose", "--out", str(out)]) == 0
    assert out.exists()


def interrupt_at(monkeypatch, stop_id):
    """Stub the model so it is interrupted (Ctrl-C) on one row; returns the ids it was asked about."""
    ids = []

    def matcher(request):
        ids.append(request["learning"]["id"])
        if ids[-1] == stop_id:
            raise KeyboardInterrupt
        return {"kind": "accuracy", "reason": "states a wrong thing"}

    monkeypatch.setattr(bck, "make_matcher", lambda: matcher)
    return ids


def test_an_interrupted_propose_keeps_the_picks_made_so_far(tmp_path, monkeypatch):
    interrupt_at(monkeypatch, uid(5))
    out = tmp_path / "proposal.json"
    with pytest.raises(KeyboardInterrupt):
        bck.main(["propose", "--out", str(out)])
    data = json.loads(out.read_text())
    assert {e["id"]: e["kind"] for e in data["model_picks"]} == {n: "accuracy" for n in map(uid, range(1, 5))}
    assert bck.main(["apply", str(out)]) == 0  # the partial file is a valid proposal


def test_a_rerun_after_an_interrupt_does_not_pay_for_saved_picks_again(tmp_path, monkeypatch):
    interrupt_at(monkeypatch, uid(5))
    with pytest.raises(KeyboardInterrupt):
        propose(tmp_path)
    asked = interrupt_at(monkeypatch, None)
    data = json.loads(propose(tmp_path).read_text())
    assert asked == [uid(5), uid(6)]
    assert [e["id"] for e in data["model_picks"]] == [uid(n) for n in range(1, 7)]


def test_a_second_interrupt_does_not_drop_picks_saved_by_the_first_run(tmp_path, learnings, monkeypatch):
    interrupt_at(monkeypatch, uid(5))
    with pytest.raises(KeyboardInterrupt):
        propose(tmp_path)
    write_rows(learnings, [row(8, "New zzz."), row(9, "Newer zzz."), *ALL_ROWS])  # new rows ahead of the saved ones
    interrupt_at(monkeypatch, uid(9))  # row 8 is saved, then Ctrl-C
    with pytest.raises(KeyboardInterrupt):
        propose(tmp_path)
    data = json.loads((tmp_path / "proposal.json").read_text())
    assert sorted(e["id"] for e in data["model_picks"]) == [uid(1), uid(2), uid(3), uid(4), uid(8)]


def test_a_saved_pick_is_asked_again_when_its_row_text_changed(tmp_path, seen, learnings):
    propose(tmp_path)
    write_rows(learnings, [{**MODEL_ABSENT, "lesson": "Do something else."}, MODEL_UNSORTED])
    seen.clear()
    propose(tmp_path)
    assert seen == [uid(3)]


@pytest.mark.parametrize("content", ["{not json", "[]", '{"model_picks": [1, {"id": []}]}'])
def test_an_existing_out_file_with_no_usable_picks_is_replaced(tmp_path, seen, content):
    (tmp_path / "proposal.json").write_text(content)
    data = json.loads(propose(tmp_path).read_text())
    assert [e["id"] for e in data["model_picks"]] == [uid(1), uid(2), uid(3), uid(4)]


def test_model_call_uses_step_model_restricted_args_and_records_cost(tmp_path, monkeypatch):
    log = tmp_path / "args.txt"
    fake = tmp_path / "fakeclaude"
    fake.write_text("#!/bin/sh\necho \"$@\" >> %s\ncat >/dev/null\n"
                    "echo '{\"type\":\"result\",\"total_cost_usd\":0.01,\"result\":\"{\\\"kind\\\": \\\"scope\\\"}\"}'\n" % log)
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    cost = tmp_path / "cost.jsonl"
    monkeypatch.setenv("CLAUDE_BIN", str(fake))
    monkeypatch.setenv("LANE_COST_FILE", str(cost))
    result = bck.propose([MODEL_ABSENT], bck.make_matcher())
    assert result["model_picks"][0]["kind"] == "scope"
    model = bck.config.CORRECTION_KIND_MODEL
    args = log.read_text()
    assert f"--model {model}" in args and "--permission-mode dontAsk" in args and "--disallowedTools Bash" in args
    assert json.loads(cost.read_text().splitlines()[0]) == {"usd": 0.01, "model": model}


def edit(out, **kind_by_row):
    """Rewrite the proposal as a user would: edit(out, r3="scope") sets row 3's kind in whichever list holds it."""
    data = json.loads(out.read_text())
    wanted = {uid(int(name[1:])): kind for name, kind in kind_by_row.items()}
    for name in bck.ENTRY_LISTS:
        for entry in data[name]:
            entry["kind"] = wanted.get(entry["id"], entry["kind"])
    out.write_text(json.dumps(data))


def kinds(path):
    return {r["id"]: r.get("correction_kind") for r in map(json.loads, path.read_text().splitlines())}


def test_apply_without_approve_writes_nothing(tmp_path, seen, learnings, capsys):
    out = propose(tmp_path)
    before = learnings.read_bytes()
    assert bck.main(["apply", str(out)]) == 0
    assert learnings.read_bytes() == before
    assert "nothing written" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        bck.main(["apply", str(out), "--appr"])  # no abbreviated approval
    assert learnings.read_bytes() == before


def test_apply_with_approve_writes_edited_picks_through_update_learning(tmp_path, seen, learnings, monkeypatch):
    out = propose(tmp_path)
    edit(out, r1="scope", r3="coherence", r6="process")  # two model picks fixed, one unplaced row given a kind
    commands = []
    real_run = bck.subprocess.run

    def spy(cmd, **kw):
        commands.append(cmd)
        return real_run(cmd, **kw)

    monkeypatch.setattr(bck.subprocess, "run", spy)
    assert bck.main(["apply", str(out), "--approve"]) == 0
    assert kinds(learnings) == {
        uid(1): "scope", uid(2): "accuracy", uid(3): "coherence", uid(4): "accuracy",
        uid(5): None, uid(6): "process", uid(7): "scope",
    }
    assert commands and all(c[1].endswith("update-learning.py") and "--correction-kind" in c for c in commands)


@pytest.mark.parametrize("bad", ["tooling", "", "Scope", 3, ["scope"]])
def test_invalid_kind_in_the_file_writes_nothing(tmp_path, seen, learnings, capsys, bad):
    out = propose(tmp_path)
    edit(out, r4=bad)  # rows 1 to 3 are valid and come first
    before = learnings.read_bytes()
    assert bck.main(["apply", str(out), "--approve"]) == 1
    assert learnings.read_bytes() == before
    assert uid(4) in capsys.readouterr().err


def break_unknown_id(data):
    data["model_picks"][-1]["id"] = uid(99)


def break_missing_kind(data):
    del data["model_picks"][-1]["kind"]


def break_missing_list(data):
    del data["unplaced"]


def break_two_kinds_for_one_row(data):
    data["unplaced"].append({"id": uid(1), "kind": "scope"})


@pytest.mark.parametrize("damage", [break_unknown_id, break_missing_kind, break_missing_list, break_two_kinds_for_one_row])
def test_a_damaged_proposal_file_writes_nothing(tmp_path, seen, learnings, damage):
    out = propose(tmp_path)
    data = json.loads(out.read_text())
    damage(data)
    out.write_text(json.dumps(data))
    before = learnings.read_bytes()
    assert bck.main(["apply", str(out), "--approve"]) == 1
    assert learnings.read_bytes() == before


def test_unreadable_proposal_file_writes_nothing(tmp_path, learnings):
    out = tmp_path / "proposal.json"
    out.write_text("{not json")
    before = learnings.read_bytes()
    assert bck.main(["apply", str(out), "--approve"]) == 1
    assert learnings.read_bytes() == before


def test_failed_update_is_reported(tmp_path, seen, learnings, capsys):
    write_rows(learnings, [{**FABRICATED_ABSENT, "bogus_field": "x"}])  # update-learning refuses an invalid row
    out = propose(tmp_path)
    before = learnings.read_bytes()
    assert bck.main(["apply", str(out), "--approve"]) == 1
    assert learnings.read_bytes() == before
    assert "bogus_field" in capsys.readouterr().err


def test_second_propose_after_apply_lists_only_rows_still_missing_a_kind(tmp_path, seen):
    out = propose(tmp_path)
    assert bck.main(["apply", str(out), "--approve"]) == 0
    seen.clear()
    data = json.loads(propose(tmp_path).read_text())
    assert [e["id"] for name in bck.ENTRY_LISTS for e in data[name]] == [uid(5), uid(6)]
    assert seen == [uid(5), uid(6)]


def test_apply_still_reads_the_word_match_list_of_an_older_proposal(tmp_path, learnings):
    out = tmp_path / "older.json"
    out.write_text(json.dumps({"model": "haiku", "word_match": [{"id": uid(1), "kind": "grounding"}],
                               "model_picks": [{"id": uid(3), "kind": "accuracy"}], "unplaced": []}))
    assert bck.main(["apply", str(out), "--approve"]) == 0
    assert kinds(learnings)[uid(1)] == "grounding" and kinds(learnings)[uid(3)] == "accuracy"


def test_apply_refuses_an_older_word_match_entry_that_is_not_a_list(tmp_path, learnings):
    out = tmp_path / "older.json"
    out.write_text(json.dumps({"word_match": {"id": uid(1)}, "model_picks": [], "unplaced": []}))
    before = learnings.read_bytes()
    assert bck.main(["apply", str(out), "--approve"]) == 1
    assert learnings.read_bytes() == before


def set_kind(path, row_id, kind):
    """Give one row a kind, as if it happened after propose."""
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    write_rows(path, [{**r, "correction_kind": kind} if r["id"] == row_id else r for r in rows])


@pytest.mark.parametrize("approve", [[], ["--approve"]])
def test_apply_skips_and_reports_a_row_given_a_kind_after_propose(tmp_path, seen, learnings, capsys, approve):
    out = propose(tmp_path)  # proposes accuracy for row 1
    set_kind(learnings, uid(1), "process")
    capsys.readouterr()
    assert bck.main(["apply", str(out), *approve]) == 0
    assert kinds(learnings)[uid(1)] == "process"
    assert kinds(learnings)[uid(2)] == ("accuracy" if approve else "unsorted")
    printed = capsys.readouterr().out
    assert f"skipped {uid(1)}: already has kind process (proposal: accuracy)" in printed
    assert ("wrote 3 rows" if approve else "3 rows would be written") in printed


KIND_DEFINITION_FILES = [
    SCRIPT.parent / "correction_kind_prompt.md",
    SCRIPT.parents[2] / "agents" / "learning" / "capture-learning.md",
    SCRIPT.parents[2] / "agents" / "learning" / "attribution-tracer.md",
]


def kind_definitions(path):
    """The '- `kind`: meaning' lines for every schema kind, in file order."""
    kinds = set(json.loads(bck.SCHEMA.read_text())["properties"]["correction_kind"]["enum"])
    lines = [line.strip() for line in path.read_text().splitlines()]
    return [line for line in lines if line.startswith("- `") and line[3:].split("`", 1)[0] in kinds]


def test_the_sorter_prompt_defines_kinds_exactly_as_the_capture_agents_do():
    """The backfill must sort old rows by the same meanings capture uses for new rows."""
    prompt, *agents = (kind_definitions(path) for path in KIND_DEFINITION_FILES)
    assert len(prompt) == len(json.loads(bck.SCHEMA.read_text())["properties"]["correction_kind"]["enum"])
    assert all(definitions == prompt for definitions in agents)
