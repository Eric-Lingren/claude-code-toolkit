"""Metrics line of lane_status (the post-merge hook appends it to the digest): the counts-only line (applied, verified,
recurred); the learning, PR, benchmark and skill-growth group functions the session line and others still use; the CLI. State dir is the per-test LANE_STATE_DIR (conftest)."""
import importlib.util
import json
import re
from pathlib import Path

import pytest

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_metrics_test", lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ls = _load("lane_status")


def row(lid, status, improves="grill-me", **extra):
    return dict({"id": lid, "status": status, "improves": improves, "timestamp": "2026-11-01T00:00:00"}, **extra)


def record(cid, pr, kind="skill", lane="learnings", extra_refs=(), target="grill-me"):
    return {"change_id": cid, "lane": lane, "kind": kind, "merged_sha": cid[4:] * 3,
            "touched_units": [f"{kind}:{target}"], "source_refs": [f"pr:{pr}", *extra_refs, "l-1"]}


def make_repo(tmp_path, rows, records, skills):
    repo = tmp_path / "repo"
    (repo / "attribution" / "change-records").mkdir(parents=True)
    for rec in records:
        (repo / "attribution" / "change-records" / f"{rec['change_id']}.json").write_text(json.dumps(rec))
    learnings = repo / "claude-code-shared" / "learnings"
    learnings.mkdir(parents=True)
    (learnings / "unified-learnings.jsonl").write_text("".join(json.dumps(learning_row) + "\n" for learning_row in rows))
    for name, words in skills.items():
        (repo / "claude-code-shared" / "skills" / name).mkdir(parents=True)
        (repo / "claude-code-shared" / "skills" / name / "SKILL.md").write_text(" ".join(["w"] * words))
    return repo, learnings


# --- learning outcomes ---

def test_learning_metrics_counts_four_outcomes_overall_and_by_skill():
    rows = [row("1", "applied"), row("2", "captured"), row("3", None), row("4", "clustered:12"),
            row("5", "stale", "pr-revise"), row("6", "needs-human-review", "pr-revise"), row("7", "rejected"),
            row("8", "invalid"), row("9", "applied", None)]
    metrics = ls.learning_metrics(rows)
    assert metrics["total"] == {"applied": 2, "pending": 3, "stale": 1, "needs_review": 1}
    assert metrics["by_skill"]["grill-me"] == {"applied": 1, "pending": 3, "stale": 0, "needs_review": 0}
    assert metrics["by_skill"]["pr-revise"] == {"applied": 0, "pending": 0, "stale": 1, "needs_review": 1}
    assert metrics["by_skill"]["unassigned"]["applied"] == 1
    text = ls.render_learnings(metrics)
    assert text.startswith("learnings: applied 2, pending 3, stale 1, needs-review 1 (by skill: ")
    assert "grill-me applied 1 pending 3" in text and "pr-revise stale 1 needs-review 1" in text


# --- PR outcomes ---

def test_pr_metrics_merge_and_revert_rate_from_change_records():
    records = [record("chg-aaa111", 10), record("chg-bbb222", 11), record("chg-ccc333", 12),
               record("chg-ddd444", 13, lane="manual"),  # not a Learning-Ids PR
               record("chg-eee555", 14, lane="manual", extra_refs=("branch:revert/chg-bbb222",))]
    rows = [row("1", "rejected", pr_url="https://github.com/o/r/pull/20"),
            row("2", "rejected", pr_url="https://github.com/o/r/pull/20"),  # same PR: counts once
            row("3", "rejected", pr_url="https://github.com/o/r/pull/21", pr_process_close=True),  # excluded
            row("4", "rejected", pr_url="https://github.com/o/r/pull/10")]  # merged PR claims it: not rejected
    metrics = ls.pr_metrics(records, rows)
    assert metrics == {"merged": 3, "reverted": 1, "rejected": 1, "merge_rate": 0.75, "revert_rate": 1 / 3}
    assert ls.render_prs(metrics) == "PRs: 3 merged, 1 rejected, 1 reverted (merge rate 0.75, revert rate 0.33)"


def test_pr_metrics_skips_rejected_rows_without_a_pr_url():
    rows = [row("1", "rejected"), row("2", "rejected", pr_url=None), row("3", "rejected", pr_url="")]
    metrics = ls.pr_metrics([], rows)
    assert metrics["rejected"] == 0 and metrics["merge_rate"] is None


def test_pr_metrics_without_prs_has_no_rates():
    metrics = ls.pr_metrics([], [])
    assert metrics["merge_rate"] is None and metrics["revert_rate"] is None
    assert "merge rate n/a, revert rate n/a" in ls.render_prs(metrics)


# --- benchmark results ---

def test_benchmark_metrics_scores_and_merged_prs_not_yet_scored():
    records = [record("chg-aaa111", 10), record("chg-bbb222", 11), record("chg-ccc333", 12), record("chg-ddd444", 13),
               record("chg-eee555", 14, kind="script"), record("chg-fff666", 15, lane="manual")]
    bench = {"10": {"pr": 10, "status": "scored", "target": "grill-me", "before": 70, "after": 75.5, "delta": 5.5,
                    "dropped": False},
             "11": {"pr": 11, "status": "scored", "target": "pr-revise", "before": 80, "after": 60, "delta": -20,
                    "dropped": True},
             "12": {"pr": 12, "status": "unscored", "target": "x"},  # no benchmark definition: settled
             "13": {"pr": 13, "status": "error", "target": "y", "attempts": 1}}  # retried later: still not scored
    metrics = ls.benchmark_metrics(bench, records)
    assert [scored_entry["pr"] for scored_entry in metrics["scored"]] == [10, 11]
    assert metrics["not_scored"] == [13] and metrics["not_scored_targets"] == {13: "grill-me"}  # script PR and manual PR are never benchmarked
    text = ls.render_benchmarks(metrics)
    assert text == ("benchmarks: 2 scored (#10 grill-me 70 -> 75.5 (+5.5); #11 pr-revise 80 -> 60 (-20) DROP), "
                    "1 merged not yet scored (#13 grill-me)")


def test_benchmark_metrics_with_no_state_file_lists_every_merged_skill_pr():
    metrics = ls.benchmark_metrics({}, [record("chg-aaa111", 10), record("chg-bbb222", 9)])
    assert metrics == {"scored": [], "not_scored": [9, 10], "not_scored_targets": {9: "grill-me", 10: "grill-me"}}
    assert ls.render_benchmarks(metrics) == "benchmarks: 0 scored, 2 merged not yet scored (#9 grill-me; #10 grill-me)"


# --- skill growth ---

def test_skill_growth_stores_word_count_per_skill_per_run_and_reports_delta(tmp_path):
    path = tmp_path / "state" / "skill-growth.json"
    first = ls.skill_growth({"a": 100, "b": 50}, path, now="t1")
    assert first["first_run"] and first["total"] == 150 and first["total_delta"] is None
    second = ls.skill_growth({"a": 120, "b": 50, "c": 10}, path, now="t2")
    assert second["deltas"] == {"a": 20, "b": 0, "c": None}
    assert second["total"] == 180 and second["total_delta"] == 30 and not second["first_run"]
    third = ls.skill_growth({"a": 90, "b": 50, "c": 10}, path, now="t3")
    assert third["deltas"]["a"] == -30  # against the previous run's value, not the first
    runs = json.loads(path.read_text())["runs"]
    assert [run["ts"] for run in runs] == ["t1", "t2", "t3"]
    assert runs[0]["words"] == {"a": 100, "b": 50} and runs[2]["words"] == {"a": 90, "b": 50, "c": 10}
    assert "(-30 vs previous run); changed: a -30" in ls.render_growth(third)
    assert "new: c" in ls.render_growth(second)
    assert "first run recorded" in ls.render_growth(first)


def test_skill_growth_keeps_only_the_newest_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(ls.config, "SKILL_GROWTH_RUNS_CAP", 2)
    path = tmp_path / "g.json"
    for run_index in range(4):
        ls.skill_growth({"a": run_index}, path, now=f"t{run_index}")
    assert [run["ts"] for run in json.loads(path.read_text())["runs"]] == ["t2", "t3"]


def test_skill_growth_unwritable_state_dir_reports_written_false_and_not_stored(tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, so the state dir cannot be created under it")
    result = ls.skill_growth({"a": 100}, blocker / "state" / "skill-growth.json", now="t1")
    assert result["written"] is False
    assert result["first_run"] and result["total"] == 100  # the deltas still stand
    assert ls.render_growth(result).endswith("; not stored (state dir not writable)")
    ok = ls.skill_growth({"a": 100}, tmp_path / "ok" / "g.json", now="t1")
    assert ok["written"] is True and "not stored" not in ls.render_growth(ok)


def test_skill_word_counts_reads_each_skill_md(tmp_path):
    repo, _ = make_repo(tmp_path, [], [], {"a": 3, "b": 7})
    assert ls.skill_word_counts(repo / "claude-code-shared" / "skills") == {"a": 3, "b": 7}


# --- the line ---

def test_metrics_line_is_counts_only_applied_verified_recurred(tmp_path):
    rows = [row("1", "applied"), row("2", "applied"), row("3", "applied", merged_sha="abc123"),
            row("4", "captured", attribution_tag={"kind": "recurrence_of", "ref": "1"}), row("5", "stale"), row("6", "needs-human-review"),
            row("7", "rejected", pr_url="https://github.com/o/r/pull/30"),
            row("8", "applied", merged_sha="def456", attribution_tag={"kind": "recurrence_of", "ref": "3"})]
    records = [record("chg-aaa111", 10), record("chg-bbb222", 11)]
    repo, learnings = make_repo(tmp_path, rows, records, {"grill-me": 40})
    line = ls.metrics_line(repo, learnings_dir=learnings, state=tmp_path / "state", now="t1")
    assert line == "metrics: applied 2, verified 2, recurred 2"
    assert "\n" not in line and "|" not in line
    assert re.findall(r"\d+", line) == ["2", "2", "2"]  # nothing numeric beyond the three counts


def test_metrics_line_counts_zero_without_rows(tmp_path):
    repo, learnings = make_repo(tmp_path, [], [], {})
    assert ls.metrics_line(repo, learnings_dir=learnings, state=tmp_path / "state", now="t") == (
        "metrics: applied 0, verified 0, recurred 0")


def test_metrics_line_leaves_out_benchmarks_prs_growth_and_drops(tmp_path):
    repo, learnings = make_repo(tmp_path, [row("1", "applied")], [record("chg-aaa111", 10)], {"grill-me": 40})
    state = tmp_path / "state"
    state.mkdir()
    (state / ls.config.BENCHMARK_FILE).write_text(json.dumps({"prs": {
        "10": {"pr": 10, "status": "scored", "target": "grill-me", "before": 60, "after": 65, "delta": 5,
               "dropped": False}}}))
    line = ls.metrics_line(repo, learnings_dir=learnings, state=state, now="t")
    assert line == "metrics: applied 1, verified 0, recurred 0"
    assert not (state / ls.config.SKILL_GROWTH_FILE).exists()  # skill growth is no longer stored by the line


def test_unreadable_learnings_log_raises(tmp_path):
    repo, learnings = make_repo(tmp_path, [], [record("chg-aaa111", 10)], {"s": 1})
    (learnings / "unified-learnings.jsonl").unlink()
    with pytest.raises(OSError):
        ls.metrics_line(repo, learnings_dir=learnings, state=tmp_path / "state", now="t")


def test_cli_appends_one_line_to_the_digest_log_and_prints_it(tmp_path, capsys):
    repo, learnings = make_repo(tmp_path, [row("1", "applied")], [], {"s": 2})
    assert ls.main(["--metrics-line", "--repo", str(repo), "--learnings-dir", str(learnings)]) == 0
    printed = capsys.readouterr().out.strip()
    log = (Path(ls.tick_record.state_dir()) / ls.config.DIGEST_LOG_FILE).read_text().splitlines()
    assert len(log) == 1 and log[0].endswith(printed) and printed == "metrics: applied 1, verified 0, recurred 0"
    assert ls.main(["--metrics-line", "--repo", str(repo), "--learnings-dir", str(learnings)]) == 0
    assert len((Path(ls.tick_record.state_dir()) / ls.config.DIGEST_LOG_FILE).read_text().splitlines()) == 2


def test_cli_exits_one_when_the_digest_cannot_be_written(tmp_path, monkeypatch, capsys):
    repo, learnings = make_repo(tmp_path, [], [], {})
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("LANE_STATE_DIR", str(blocker / "sub"))
    assert ls.main(["--metrics-line", "--repo", str(repo), "--learnings-dir", str(learnings)]) == 1
    assert "metrics line not written" in capsys.readouterr().err
