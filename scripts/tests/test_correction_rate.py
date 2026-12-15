"""Tests for the per-skill correction-rate metric (usage/correction-rate.py).

The script filename has a hyphen, so it is loaded through importlib.
"""

import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest

SCRIPT = (pathlib.Path(__file__).resolve().parents[1]
          / "usage" / "correction-rate.py")


def load_module(name="correction_rate"):
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def mod():
    return load_module()


def learning(ts, improves, **extra):
    return {"type": "attribution", "timestamp": ts, "improves": improves, **extra}


def snap_file(path, weeks):
    """weeks: {"2026-W44": {"tdd": {"sonnet": 3, "opus": 1}}}"""
    path.write_text(json.dumps({
        wk: {"adherence": {"skills": {s: {"exp": "sonnet", "mix": mix}
                                      for s, mix in skills.items()}}}
        for wk, skills in weeks.items()}))


# 2026-11-02 is Monday of ISO week 2026-W45; 2026-10-26 is Monday of W44.
W45_DAY = "2026-11-03T10:00:00Z"
W44_DAY = "2026-10-27T10:00:00Z"
W43_DAY = "2026-10-20T10:00:00Z"
W42_DAY = "2026-10-13T10:00:00Z"
W41_DAY = "2026-10-06T10:00:00Z"


def test_iso_week_of_timestamp(mod):
    assert mod.iso_week(W45_DAY) == "2026-W45"
    assert mod.iso_week("2026-11-02T00:00:00Z") == "2026-W45"
    assert mod.iso_week("2026-11-01T23:59:59Z") == "2026-W44"
    assert mod.iso_week("garbage") is None
    assert mod.iso_week(None) is None


def test_rate_is_learnings_over_summed_runs_across_two_hosts(mod, tmp_path):
    snap_file(tmp_path / "snapshots-alpha.json",
              {"2026-W45": {"tdd": {"sonnet": 4, "opus": 2}}})
    snap_file(tmp_path / "snapshots-beta.json",
              {"2026-W45": {"tdd": {"sonnet": 6}}})
    runs = mod.load_run_counts(str(tmp_path))
    assert runs == {"tdd": {"2026-W45": 12}}
    learnings = [learning(W45_DAY, "tdd"), learning(W45_DAY, "tdd"),
                 learning(W45_DAY, "tdd"), learning(W45_DAY, "other")]
    out = mod.compute(learnings, runs, "2026-W45")
    tdd = out["skills"]["tdd"]
    assert tdd["learnings"] == 3
    assert tdd["runs"] == 12
    assert tdd["rate"] == pytest.approx(3 / 12)
    assert tdd["window_weeks"] == 1
    assert tdd["alarmable"] is True


def test_exactly_ten_runs_is_alarmable_in_one_week(mod):
    out = mod.compute([learning(W45_DAY, "tdd")], {"tdd": {"2026-W45": 10}},
                      "2026-W45")
    assert out["skills"]["tdd"]["alarmable"] is True
    assert out["skills"]["tdd"]["window_weeks"] == 1


def test_under_ten_runs_widens_window_until_ten(mod):
    runs = {"tdd": {"2026-W45": 4, "2026-W44": 3, "2026-W43": 4, "2026-W42": 50}}
    learnings = [learning(W45_DAY, "tdd"), learning(W43_DAY, "tdd"),
                 learning(W42_DAY, "tdd")]
    skill_trend = mod.compute(learnings, runs, "2026-W45")["skills"]["tdd"]
    # W45 (4) -> +W44 (7) -> +W43 (11): stops at 3 weeks, W42 never counted.
    assert skill_trend["window_weeks"] == 3
    assert skill_trend["runs"] == 11
    assert skill_trend["learnings"] == 2
    assert skill_trend["rate"] == pytest.approx(2 / 11)
    assert skill_trend["alarmable"] is True


def test_still_under_ten_after_four_weeks_stays_non_alarmable(mod):
    runs = {"tdd": {"2026-W45": 1, "2026-W44": 1, "2026-W43": 1, "2026-W42": 1,
                    "2026-W41": 500}}
    learnings = [learning(d, "tdd") for d in
                 (W45_DAY, W44_DAY, W43_DAY, W42_DAY, W41_DAY)]
    skill_trend = mod.compute(learnings, runs, "2026-W45")["skills"]["tdd"]
    assert skill_trend["window_weeks"] == 4
    assert skill_trend["runs"] == 4
    assert skill_trend["learnings"] == 4
    assert skill_trend["rate"] == pytest.approx(1.0)
    assert skill_trend["alarmable"] is False


def test_learnings_without_improves_are_excluded_and_counted(mod):
    learnings = [learning(W45_DAY, "tdd"), learning(W45_DAY, None),
                 learning(W44_DAY, ""), {"timestamp": W45_DAY}]
    out = mod.compute(learnings, {"tdd": {"2026-W45": 10}}, "2026-W45")
    assert out["unattributed"] == 3
    assert out["skills"]["tdd"]["learnings"] == 1
    assert list(out["skills"]) == ["tdd"]


def test_skill_with_learnings_but_no_runs_has_no_rate(mod):
    out = mod.compute([learning(W45_DAY, "ghost")], {}, "2026-W45")
    ghost = out["skills"]["ghost"]
    assert ghost["runs"] == 0
    assert ghost["rate"] is None
    assert ghost["alarmable"] is False


def test_skill_with_runs_but_no_learnings_has_zero_rate(mod):
    out = mod.compute([], {"tdd": {"2026-W45": 12}}, "2026-W45")
    assert out["skills"]["tdd"]["rate"] == 0
    assert out["skills"]["tdd"]["alarmable"] is True


def run_cli(report_dir, learnings_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--week", "2026-W45",
         "--report-dir", str(report_dir), "--learnings", str(learnings_path)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_hook_audit_data_does_not_affect_result(tmp_path):
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    snap_file(report_dir / "snapshots-alpha.json",
              {"2026-W45": {"tdd": {"sonnet": 10}}})
    lj = tmp_path / "l.jsonl"
    lj.write_text(json.dumps(learning(W45_DAY, "tdd")) + "\n")
    before = run_cli(report_dir, lj)
    assert before["skills"]["tdd"]["learnings"] == 1
    # Drop a hook-audit.jsonl next to both inputs; the CLI must ignore it.
    audit_line = json.dumps(
        {"timestamp": W45_DAY, "skill": "tdd", "improves": "tdd", "event": "blocked"})
    for d in (report_dir, tmp_path):
        (d / "hook-audit.jsonl").write_text("\n".join([audit_line] * 50))
    after = run_cli(report_dir, lj)
    assert before == after
    # No entry point takes an audit-log argument.
    helptext = " ".join(subprocess.run(
        [sys.executable, str(SCRIPT), "--help"],
        capture_output=True, text=True).stdout.lower().split())
    assert "audit" not in helptext.replace("hook-audit.jsonl is not used", "")


def test_learnings_outside_window_or_after_week_are_ignored(mod):
    learnings = [learning(W45_DAY, "tdd"), learning("2026-11-10T10:00:00Z", "tdd"),
                 learning("2026-01-05T10:00:00Z", "tdd")]
    skill_trend = mod.compute(learnings, {"tdd": {"2026-W45": 10}}, "2026-W45")["skills"]["tdd"]
    assert skill_trend["learnings"] == 1


def test_week_arithmetic_crosses_year_boundary(mod):
    assert mod.weeks_back("2027-W01", 3) == ["2027-W01", "2026-W53", "2026-W52"]


def test_load_learnings_skips_bad_lines(mod, tmp_path):
    p = tmp_path / "l.jsonl"
    p.write_text(json.dumps({"improves": "tdd"}) + "\n{bad\n\n")
    assert mod.load_learnings(str(p)) == [{"improves": "tdd"}]
    assert mod.load_learnings(str(tmp_path / "missing.jsonl")) == []


def test_cli_prints_json(tmp_path):
    snap_file(tmp_path / "snapshots-alpha.json", {"2026-W45": {"tdd": {"sonnet": 10}}})
    lj = tmp_path / "l.jsonl"
    lj.write_text(json.dumps(learning(W45_DAY, "tdd")) + "\n"
                  + json.dumps(learning(W45_DAY, None)) + "\n")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--week", "2026-W45",
         "--report-dir", str(tmp_path), "--learnings", str(lj)],
        capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["week"] == "2026-W45"
    assert out["unattributed"] == 1
    assert out["skills"]["tdd"]["rate"] == pytest.approx(0.1)


def lane_row(status, **extra):
    return {"id": "x", "improves": "skill-x", "status": status, **extra}


def test_lane_rates_three_merged_one_rejected(mod):
    rows = [lane_row("applied", merged_sha="a")] * 3 + [lane_row("rejected")]
    metrics = mod.lane_metrics(rows)
    assert metrics["merge_rate"] == 0.75
    assert metrics["rejected_rate"] == 0.25
    assert metrics["by_target"]["skill-x"]["merge_rate"] == 0.75


def test_lane_changes_requested_zero_when_none(mod):
    metrics = mod.lane_metrics([lane_row("applied", merged_sha="a"), lane_row("captured")])
    assert metrics["changes_requested"] == 0
    assert metrics["changes_requested_rate"] == 0


def test_lane_empty_and_non_lane_applied_ignored(mod):
    metrics = mod.lane_metrics([lane_row("applied")])
    assert metrics["resolved"] == 0 and metrics["merge_rate"] == 0


def test_lane_digest_lines_print_rates(mod):
    rows = [lane_row("applied", merged_sha="a")] * 3 + [lane_row("rejected")]
    text = "\n".join(mod.render_lane_digest(mod.lane_metrics(rows)))
    assert "merge rate: 0.75" in text
    assert "rejected rate: 0.25" in text
    assert "changes-requested rate: 0.00" in text


# Characterization of the per-learning lane rates (rows with no pr_url count one by one).
def test_characterize_lane_per_learning_rates_seven_rejected_three_merged(mod):
    rows = ([lane_row("rejected") for _ in range(7)]
            + [lane_row("applied", merged_sha="a") for _ in range(3)])
    metrics = mod.lane_metrics(rows)
    assert (metrics["merged"], metrics["rejected"], metrics["changes_requested"]) == (3, 7, 0)
    assert metrics["resolved"] == 10
    assert metrics["merge_rate"] == pytest.approx(0.3)
    assert metrics["rejected_rate"] == pytest.approx(0.7)
    assert metrics["by_target"]["skill-x"]["rejected_rate"] == pytest.approx(0.7)


def test_characterize_lane_per_learning_rates_split_by_target(mod):
    rows = [lane_row("applied", merged_sha="a"),
            lane_row("rejected", improves="skill-y"),
            lane_row("rejected", improves="skill-y")]
    metrics = mod.lane_metrics(rows)
    assert metrics["by_target"]["skill-x"]["merge_rate"] == 1
    assert metrics["by_target"]["skill-y"]["rejected_rate"] == 1
    assert list(metrics["by_target"]) == ["skill-x", "skill-y"]


def test_characterize_lane_digest_lines_exact_format(mod):
    rows = [lane_row("applied", merged_sha="a")] * 3 + [lane_row("rejected")]
    lines = mod.render_lane_digest(mod.lane_metrics(rows))
    assert lines[0] == "lane health: 4 PRs resolved"
    assert lines[1] == "  merge rate: 0.75 (3 PRs)"
    assert lines[2] == "  rejected rate: 0.25 (1 PRs)"


# Per-PR rates: rows sharing a pr_url are one PR.
def pr_rows(url, status, n, **extra):
    base = {"merged_sha": "a"} if status == "applied" else {}
    return [lane_row(status, pr_url=url, **base, **extra) for _ in range(n)]


def test_closed_seven_learning_pr_is_one_rejected_pr_next_to_three_merged(mod):
    rows = (pr_rows("https://x/pull/1", "applied", 2) + pr_rows("https://x/pull/2", "applied", 1)
            + pr_rows("https://x/pull/3", "applied", 4) + pr_rows("https://x/pull/4", "rejected", 7))
    metrics = mod.lane_metrics(rows)
    assert (metrics["merged"], metrics["rejected"]) == (3, 1)
    assert metrics["resolved"] == 4
    assert metrics["merge_rate"] == 0.75
    assert metrics["rejected_rate"] == 0.25
    assert metrics["learnings"] == {"merged": 7, "rejected": 7, "changes_requested": 0}
    assert metrics["by_target"]["skill-x"]["rejected_rate"] == 0.25


def test_process_close_prs_excluded_from_rates(mod):
    rows = (pr_rows("https://x/pull/1", "applied", 2) + pr_rows("https://x/pull/2", "rejected", 3)
            + pr_rows("https://x/pull/9", "rejected", 7, pr_process_close=True))
    metrics = mod.lane_metrics(rows)
    assert (metrics["merged"], metrics["rejected"], metrics["resolved"]) == (1, 1, 2)
    assert metrics["rejected_rate"] == 0.5
    assert metrics["process_closed"] == 1
    assert metrics["learnings"]["rejected"] == 3
    text = "\n".join(mod.render_lane_digest(metrics))
    assert "excluded from rates: 1 PR(s) closed for process reasons" in text


def test_only_process_closes_gives_zero_rates(mod):
    metrics = mod.lane_metrics(pr_rows("https://x/pull/9", "rejected", 2, pr_process_close=True))
    assert metrics["resolved"] == 0 and metrics["rejected_rate"] == 0 and metrics["process_closed"] == 1


def test_mixed_outcome_pr_counts_once_as_merged(mod):
    rows = pr_rows("https://x/pull/1", "applied", 2) + pr_rows("https://x/pull/1", "rejected", 1)
    metrics = mod.lane_metrics(rows)
    assert (metrics["merged"], metrics["rejected"]) == (1, 0)


def test_per_target_rates_count_prs(mod):
    rows = (pr_rows("https://x/pull/1", "rejected", 5, improves="skill-y")
            + pr_rows("https://x/pull/2", "applied", 1, improves="skill-y"))
    assert mod.lane_metrics(rows)["by_target"]["skill-y"]["merge_rate"] == 0.5


# Changes-requested processing: the write-back logs changes_requested_processed (the PR stays open and the row is
# written as captured), so the PR-level rate stays 0 while the activity shows from the events.
def cr_event(pr, ts="2026-11-05T10:00:00Z"):
    return {"event": "changes_requested_processed", "pr": pr, "ts": ts}


def test_lane_counts_processed_changes_requested_events_per_pr(mod):
    events = [cr_event(133), cr_event(140), cr_event(133), {"event": "kick_done"}, {"event": "pr_opened", "pr": 5}]
    metrics = mod.lane_metrics([lane_row("applied", merged_sha="a")], events)
    assert metrics["changes_requested_processed"] == 3
    assert metrics["changes_requested_processed_prs"] == {133: 2, 140: 1}
    assert metrics["changes_requested"] == 0 and metrics["changes_requested_rate"] == 0  # PR-level rate is unchanged


def test_lane_no_processed_events_is_zero_and_default(mod):
    for metrics in (mod.lane_metrics([]), mod.lane_metrics([], [])):
        assert metrics["changes_requested_processed"] == 0
        assert metrics["changes_requested_processed_prs"] == {}


def test_digest_shows_processed_changes_requested_with_count_and_pr(mod):
    metrics = mod.lane_metrics([lane_row("applied", merged_sha="a")], [cr_event(133)])
    lines = mod.render_lane_digest(metrics)
    assert "  changes-requested rate: 0.00 (0 PRs)" in lines
    assert "  changes-requested processed: 1 (#133)" in lines


def test_digest_processed_line_lists_repeat_rounds_and_several_prs(mod):
    metrics = mod.lane_metrics([], [cr_event(140), cr_event(133), cr_event(133)])
    assert "  changes-requested processed: 3 (#133 x2, #140)" in mod.render_lane_digest(metrics)


def test_digest_omits_processed_line_when_none(mod):
    text = "\n".join(mod.render_lane_digest(mod.lane_metrics([lane_row("applied", merged_sha="a")])))
    assert "changes-requested processed" not in text


def test_load_events_skips_bad_lines_and_missing_file(mod, tmp_path):
    p = tmp_path / "lane-events.jsonl"
    p.write_text(json.dumps(cr_event(7)) + "\nnot json\n\n[1]\n")
    assert mod.load_events(p) == [cr_event(7)]
    assert mod.load_events(tmp_path / "missing.jsonl") == []


# --- per-fix correction-rate trend around applied fixes ---

def weeks_ending(week, count):
    """`count` ISO weeks ending at `week`, newest first."""
    return load_module().weeks_back(week, count)


def applied_row(fix_id, skill, applied_at, **extra):
    return {"id": fix_id, "type": "attribution", "timestamp": "2026-09-01T10:00:00Z",
            "improves": skill, "status": "applied", "applied_at": applied_at,
            "merged_sha": "abc1234", **extra}


def test_fix_trend_has_four_points_before_and_four_after_with_marker(mod):
    # apply 2026-10-27 = W44; before W40..W43, after W45..W48.
    fix = applied_row("fix-1", "tdd", "2026-10-27T10:00:00Z")
    runs = {"tdd": {wk: 10 for wk in weeks_ending("2026-W48", 9)}}
    rows = [fix, learning("2026-10-06T10:00:00Z", "tdd"),   # W41 correction
            learning("2026-11-10T10:00:00Z", "tdd")]       # W46 correction
    trend = mod.fix_trends(rows, runs)
    assert len(trend) == 1
    entry = trend[0]
    assert entry["marker_week"] == "2026-W44"
    assert [p["week"] for p in entry["before"]] == ["2026-W40", "2026-W41", "2026-W42", "2026-W43"]
    assert [p["week"] for p in entry["after"]] == ["2026-W45", "2026-W46", "2026-W47", "2026-W48"]
    assert entry["before"][1]["rate"] == 0.1
    assert entry["after"][1]["rate"] == 0.1


def test_fix_trend_recurrence_count_zero_when_never_fired(mod):
    fix = applied_row("fix-1", "tdd", "2026-10-27T10:00:00Z")
    assert mod.fix_trends([fix], {})[0]["recurrences"] == 0


def test_fix_trend_recurrence_count_counts_rows_referencing_fix(mod):
    fix = applied_row("fix-1", "tdd", "2026-10-27T10:00:00Z")
    tag = {"kind": "recurrence_of", "ref": "fix-1"}
    rows = [fix, learning(W45_DAY, "tdd", attribution_tag=tag),
            learning(W44_DAY, "tdd", attribution_tag=tag),
            learning(W44_DAY, "tdd", attribution_tag={"kind": "recurrence_of", "ref": "other"}),
            learning(W44_DAY, "tdd", attribution_tag={"kind": "new_defect", "ref": None})]
    assert mod.fix_trends(rows, {})[0]["recurrences"] == 2


def test_fix_trend_report_has_no_delta_number(mod):
    fix = applied_row("fix-1", "tdd", "2026-10-27T10:00:00Z")
    runs = {"tdd": {wk: 10 for wk in weeks_ending("2026-W48", 9)}}
    text = "\n".join(mod.render_fix_trends(mod.fix_trends([fix], runs)))
    assert "fix-1" in text and "tdd" in text and "recurrences: 0" in text
    assert "delta" not in text.lower()
    assert "<-- applied" in text
    assert "+" not in text and "change:" not in text.lower()


def test_fix_trend_leaves_out_legacy_applied_rows_without_applied_at(mod):
    legacy = applied_row("old", "tdd", "x")
    del legacy["applied_at"]
    assert mod.fix_trends([legacy], {}) == []
    assert mod.render_fix_trends([]) == ["no applied fixes with an applied_at stamp yet"]


def test_fix_trend_skips_unparseable_applied_at_and_missing_skill(mod):
    bad = applied_row("bad", "tdd", "garbage")
    noskill = applied_row("nos", None, "2026-10-27T10:00:00Z")
    assert mod.fix_trends([bad, noskill], {}) == []
