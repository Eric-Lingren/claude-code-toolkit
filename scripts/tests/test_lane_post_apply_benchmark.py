"""Post-apply benchmark: an /improve-skill-learnings apply on a scorable skill queues its commit (no prompt, no flag, no
model run); `interactive_run.py benchmark` then starts one background before/after benchmark per skill for the whole
session (parent of the first apply to the last apply); a non-scorable skill queues nothing; both commits are scored with the post-apply
eval.json; the result is stored under the commit sha and a drop beyond the skill's threshold is flagged; the post-merge
hook path never starts a model or a benchmark.

Nothing here runs a model: the spawn and the runner are fakes, and conftest's spawned_benchmarks fixture intercepts the
real spawn."""
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

from test_lane_interactive_run_test_case import fake_draft, load_ir, propose, setup
from test_lane_interactive_run import git

ROOT = Path(__file__).resolve().parents[3]
SHARED = ROOT / "claude-code-shared"
LANE = SHARED / "scripts" / "learnings-lane"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_post_apply_test", LANE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lb = _load("lane_benchmark")


# --- apply queues, the session flush spawns once -------------------------------------------------------------------

def test_apply_to_a_scorable_skill_queues_without_spawning_or_prompting(tmp_path, monkeypatch, spawned_benchmarks):
    ir, repo, skill_md, eval_file, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo, fake_draft())
    calls = []
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("the apply must not prompt"))
    sha = ir.apply(proposal, lambda *args, **kwargs: None, spawn=lambda *args: calls.append(args))
    assert sha and calls == [] and spawned_benchmarks == []
    parent = git(repo, "rev-parse", sha + "^")
    assert ir.load_pending() == {"to-seed": {"base": parent, "head": sha, "repo": str(proposal["repo"])}}


def test_a_session_of_applies_is_benchmarked_once_from_the_first_parent_to_the_last_commit(tmp_path, monkeypatch):
    ir, repo, skill_md, eval_file, jl = setup(tmp_path, monkeypatch)
    calls = []
    first = ir.apply(propose(ir, jl, repo, fake_draft()), lambda *args, **kwargs: None,
                     spawn=lambda *args: calls.append(args))
    skill_md.write_text(skill_md.read_text().replace("\nadded L1", ""))  # let the fake draft apply again
    git(repo, "commit", "-qam", "reset")
    last = ir.apply(propose(ir, jl, repo, fake_draft()), lambda *args, **kwargs: None,
                    spawn=lambda *args: calls.append(args))
    assert calls == [] and first != last
    started = ir.flush_benchmarks(spawn=lambda *args: calls.append(args))
    base = git(repo, "rev-parse", first + "^")
    assert started == [("to-seed", base, last)] and calls == [("to-seed", last, str(repo), base)]
    assert ir.load_pending() == {} and ir.flush_benchmarks(spawn=lambda *args: calls.append(args)) == []


def test_the_real_flush_runs_lane_benchmark_commit_detached_with_the_base(tmp_path, monkeypatch, spawned_benchmarks):
    ir, repo, skill_md, eval_file, jl = setup(tmp_path, monkeypatch)
    sha = ir.apply(propose(ir, jl, repo, fake_draft()), lambda *args, **kwargs: None)
    assert spawned_benchmarks == []
    assert ir.main(["benchmark"]) == 0
    assert len(spawned_benchmarks) == 1
    argv = spawned_benchmarks[0]
    assert argv[1].endswith("lane_benchmark.py") and argv[2:5] == ["commit", "to-seed", sha]
    assert argv[argv.index("--base") + 1] == git(repo, "rev-parse", sha + "^")


def test_a_pending_head_on_another_branch_is_started_and_a_fresh_entry_begins(tmp_path, monkeypatch):
    ir, repo, skill_md, eval_file, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo, fake_draft())
    calls = []
    sha = ir.apply(proposal, lambda *args, **kwargs: None, spawn=lambda *args: calls.append(args))
    doc = ir.load_pending()
    doc["to-seed"]["head"] = "0" * 40  # not an ancestor of the next commit
    ir._save_pending(ir.pending_path(), doc)
    assert ir.record_benchmark(proposal, sha, spawn=lambda *args: calls.append(args)) is True
    assert calls == [("to-seed", "0" * 40, str(proposal["repo"]), doc["to-seed"]["base"])]
    assert ir.load_pending()["to-seed"]["head"] == sha


def test_apply_to_a_non_scorable_skill_queues_nothing(tmp_path, monkeypatch, spawned_benchmarks):
    ir, repo, skill_md, eval_file, jl = setup(tmp_path, monkeypatch, with_eval=False)
    proposal = propose(ir, jl, repo, fake_draft())
    sha = ir.apply(proposal, lambda *args, **kwargs: None)
    assert sha and ir.load_pending() == {} and spawned_benchmarks == []


def test_apply_with_no_commit_queues_nothing(tmp_path, monkeypatch):
    ir, repo, skill_md, eval_file, jl = setup(tmp_path, monkeypatch)
    proposal = propose(ir, jl, repo, fake_draft())
    assert ir.record_benchmark(proposal, None) is False and ir.load_pending() == {}


def test_a_failed_spawn_never_fails_the_flush(tmp_path, monkeypatch, capsys):
    ir, repo, skill_md, eval_file, jl = setup(tmp_path, monkeypatch)
    sha = ir.apply(propose(ir, jl, repo, fake_draft()), lambda *args, **kwargs: None)

    def boom(*args):
        raise OSError("no fork")

    assert sha and "added L1" in skill_md.read_text()
    assert ir.flush_benchmarks(spawn=boom) == []
    assert "background benchmark not started: no fork" in capsys.readouterr().err


def test_benchmark_cli_with_nothing_pending_says_so(capsys, spawned_benchmarks):
    ir = load_ir()
    assert ir.main(["benchmark"]) == 0
    assert "no pending benchmark" in capsys.readouterr().out and spawned_benchmarks == []


# --- both commits scored with the post-apply eval.json ---------------------------------------------------------------

def make_apply_history(tmp_path):
    """A repo whose last commit is an apply: it edits the skill and appends a scenario to the skill's eval.json."""
    repo = tmp_path / "hist"
    skill_dir = repo / "claude-code-shared" / "skills" / "alpha"
    eval_dir = repo / "claude-code-shared" / "skills" / "improve-skill-benchmarks" / "runs" / "alpha"
    skill_dir.mkdir(parents=True)
    eval_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("one\n")
    (eval_dir / "eval.json").write_text(json.dumps({"scenarios": ["old"]}))
    for args in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "."],
                 ["commit", "-qm", "base"]):
        git(repo, *args)
    (skill_dir / "SKILL.md").write_text("one\ntwo\n")
    (eval_dir / "eval.json").write_text(json.dumps({"scenarios": ["old", "new"]}))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "apply")
    return repo, git(repo, "rev-parse", "HEAD")


class Factory:
    """runner_factory fake: records the eval file's content when each run happens and the revs scored."""

    def __init__(self, scores):
        self.scores = dict(scores)
        self.runs = []
        self.factory_calls = 0

    def __call__(self, repo, eval_file):
        self.factory_calls += 1

        def run_benchmark(skill, rev, timeout=None):
            self.runs.append((skill, rev, json.loads(Path(eval_file).read_text())))
            return self.scores[rev.endswith("^")]

        return run_benchmark


def test_both_commits_are_scored_with_the_post_apply_eval_json(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    factory = Factory({True: 80, False: 82})
    record = lb.score_commit("alpha", sha, str(repo), runner_factory=factory, state_path=tmp_path / "b.json")
    calibration = [("alpha", sha + "^")] * lb.config.CALIBRATION_RUNS
    assert [(skill, rev) for skill, rev, _ in factory.runs] == calibration + [("alpha", sha + "^"), ("alpha", sha)]
    assert all(doc == {"scenarios": ["old", "new"]} for _, _, doc in factory.runs)  # not the pre-apply file
    assert factory.factory_calls == 1 and record["status"] == "scored"


# --- stored under the sha, drop flagged beyond the threshold ----------------------------------------------------------

def test_result_is_stored_under_the_commit_sha(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    path = tmp_path / "benchmarks.json"
    lb.score_commit("alpha", sha, str(repo), runner_factory=Factory({True: 80, False: 82}), state_path=path)
    stored = json.loads(path.read_text())["commits"][sha]
    assert (stored["target"], stored["before"], stored["after"], stored["delta"], stored["dropped"]) == ("alpha", 80, 82, 2, False)
    assert lb.load_commit_records(path) == {sha: stored}


def test_a_drop_larger_than_the_skill_threshold_is_flagged(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    path = tmp_path / "benchmarks.json"
    path.write_text(json.dumps({"prs": {}, "thresholds": {"alpha": {"threshold": 16, "scores": [80, 82, 88],
                                                                    "scenario_count": 5}}}))
    # drop of 15 is inside the skill's 16 point noise floor: not flagged (it would be under the 5 point default)
    inside = lb.score_commit("alpha", sha, str(repo), runner_factory=Factory({True: 90, False: 75}), state_path=path)
    assert inside["threshold"] == 16 and inside["dropped"] is False
    outside = lb.score_commit("alpha", sha, str(repo), runner_factory=Factory({True: 90, False: 70}), state_path=path)
    assert outside["dropped"] is True and outside["delta"] == -20
    doc = json.loads(path.read_text())
    assert doc["commits"][sha]["dropped"] is True and doc["thresholds"]["alpha"]["threshold"] == 16  # kept


def test_without_a_stored_threshold_the_default_drop_points_apply(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    path = tmp_path / "benchmarks.json"
    record = lb.score_commit("alpha", sha, str(repo), runner_factory=Factory({True: 90, False: 80}), state_path=path)
    assert record["threshold"] == lb.config.BENCHMARK_DROP_POINTS and record["dropped"] is True


# --- the noise floor is calibrated before the threshold is read -----------------------------------------------------------

class SequenceFactory:
    """runner_factory fake returning scores in call order; records the revs scored."""

    def __init__(self, scores):
        self.scores = list(scores)
        self.revs = []

    def __call__(self, repo, eval_file):
        def run_benchmark(skill, rev, timeout=None):
            self.revs.append(rev)
            return self.scores[len(self.revs) - 1]
        return run_benchmark


def test_score_commit_calibrates_then_uses_the_stored_threshold(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    path = tmp_path / "benchmarks.json"
    # three calibration runs spread 80..88 -> threshold 16; then before 90, after 75: a 15 drop is inside it
    factory = SequenceFactory([80, 82, 88, 90, 75])
    record = lb.score_commit("alpha", sha, str(repo), runner_factory=factory, state_path=path)
    assert record["threshold"] == 16 and record["dropped"] is False and record["delta"] == -15
    stored = json.loads(path.read_text())["thresholds"]["alpha"]
    assert stored["threshold"] == 16 and stored["scenario_count"] == 2  # the post-apply eval.json's scenarios
    assert factory.revs == [sha + "^"] * 4 + [sha]


def test_score_commit_skips_calibration_while_the_stored_one_is_fresh(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    path = tmp_path / "benchmarks.json"
    path.write_text(json.dumps({"prs": {}, "thresholds": {"alpha": {"threshold": 16, "scores": [80, 82, 88],
                                                                    "scenario_count": 2}}}))
    factory = SequenceFactory([90, 70])
    record = lb.score_commit("alpha", sha, str(repo), runner_factory=factory, state_path=path)
    assert factory.revs == [sha + "^", sha] and record["threshold"] == 16 and record["dropped"] is True


def test_a_calibration_with_no_score_falls_back_to_the_default_drop_points(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    path = tmp_path / "benchmarks.json"
    factory = SequenceFactory([80, None, 88, 90, 80])
    record = lb.score_commit("alpha", sha, str(repo), runner_factory=factory, state_path=path)
    assert record["threshold"] == lb.config.BENCHMARK_DROP_POINTS and record["dropped"] is True
    assert lb.load_thresholds(path) == {}


def test_pr_records_saved_later_keep_the_commit_record(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    path = tmp_path / "benchmarks.json"
    lb.score_commit("alpha", sha, str(repo), runner_factory=Factory({True: 80, False: 82}), state_path=path)
    lb._save(path, {"7": {"status": "scored"}})
    assert sha in lb.load_commit_records(path) and "7" in lb.load_records(path)


def test_a_failed_run_is_stored_as_an_error_and_never_raises(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    path = tmp_path / "benchmarks.json"

    def broken(repo_dir, eval_file):
        def run_benchmark(skill, rev, timeout=None):
            raise RuntimeError("claude -p exited 1")
        return run_benchmark

    record = lb.score_commit("alpha", sha, str(repo), runner_factory=broken, state_path=path)
    assert record["status"] == "error" and "exited 1" in record["error"]
    assert lb.load_commit_records(path)[sha]["status"] == "error"


def test_commit_cli_refuses_a_non_scorable_skill(capsys):
    assert lb.main(["commit", "no-such-skill", "abcdef1"]) == 2
    assert "scorable" in capsys.readouterr().err


# --- the post-merge hook never starts a model or a benchmark ----------------------------------------------------------

HOOK_SCRIPTS = ("lane_writeback.py", "lane_status.py", "tick_record.py", "exit_bar.py")
FORBIDDEN = ("score_commit", "spawn_benchmark", "record_benchmark", "flush_benchmarks", "default_runner", "run_benchmark(",
             "lane_benchmark.py commit", "CLAUDE_BIN", "run_killpg")


def test_post_merge_hook_never_references_the_benchmark_or_a_model():
    hook = (ROOT / ".githooks" / "post-merge").read_text()
    code = "\n".join(line for line in hook.splitlines() if not line.lstrip().startswith("#"))
    assert "lane_benchmark" not in code and "CLAUDE_BIN" not in code
    assert not re.search(r"(?<![\w/.-])claude(?![\w.-])", code)  # no `claude` command (claude-code-shared paths are fine)
    # every lane script the hook runs
    for line in code.splitlines():
        match = re.search(r'\$REPO/claude-code-shared/scripts/([\w/.-]+)"', line)
        if match:
            assert "lane_benchmark" not in match.group(1)
    for name in HOOK_SCRIPTS:
        text = (LANE / name).read_text()
        for needle in FORBIDDEN:
            assert needle not in text, f"{name} contains {needle!r}"


def test_the_metrics_line_run_by_the_hook_spawns_nothing(tmp_path, monkeypatch, spawned_benchmarks, capsys):
    ls = _load("lane_status")
    ran = []
    real_run = subprocess.run

    def watching_run(args, *a, **kw):
        ran.append(args)
        return real_run(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", watching_run)
    learnings = tmp_path / "learnings"
    learnings.mkdir()
    monkeypatch.setenv("LOG_LEARNING_DEST", str(learnings))  # never the real unified-learnings.jsonl
    (learnings / "unified-learnings.jsonl").write_text(
        json.dumps({"id": "L1", "status": "applied", "merged_sha": "abc1234"}) + "\n")
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("LANE_STATE_DIR", str(state))
    # a scorable merged change plus a dropped commit record: the input that could start a benchmark if anything did
    (state / ls.config.BENCHMARK_FILE).write_text(json.dumps({"prs": {}, "commits": {
        "abc1234": {"status": "scored", "dropped": True, "target": "alpha", "before": 90, "after": 70, "delta": -20}}}))
    repo = tmp_path / "repo"
    repo.mkdir()
    assert ls.main(["--metrics-line", "--repo", str(repo)]) == 0
    assert capsys.readouterr().out.strip() == "metrics: applied 0, verified 1, recurred 0"
    assert "SCORE DROP alpha" in ls.session_line(str(repo))
    assert spawned_benchmarks == []
    assert not any("claude" in str(args[0]).lower() for args in ran if isinstance(args, (list, tuple)) and args)


# --- the capped score set -------------------------------------------------------------------------------------------

def _case(n, held, kind="k"):
    return {"name": f"c{n}", "source_id": f"L{n}", "correction_kind": kind, "held_out": held}


def _eight():
    # c0..c7 oldest to newest: 5 tuning (c0..c4), 3 held out (c5..c7)
    return [_case(n, n >= 5) for n in range(8)]


def test_score_set_takes_5_of_8_confirmed_first_newest_first():
    kept = lb.select_score_set(_eight(), confirmed={"L0", "L1", "L3"})
    # tuning: confirmed c0, c1, c3 beat the newer unconfirmed c4, c2; held out: c7, c6 (c5 is over the cap)
    assert [sc["name"] for sc in kept] == ["c0", "c1", "c3", "c6", "c7"]
    assert sum(1 for sc in kept if not sc["held_out"]) == 3 and sum(1 for sc in kept if sc["held_out"]) == 2


def test_score_set_with_nothing_confirmed_is_newest_first():
    kept = lb.select_score_set(_eight())
    assert [sc["name"] for sc in kept] == ["c2", "c3", "c4", "c6", "c7"]


def test_a_later_added_case_beyond_the_cap_is_not_forced_into_the_set():
    cases = _eight()
    confirmed = {"L0", "L1", "L2", "L5", "L6"}
    full = [sc["name"] for sc in lb.select_score_set(cases, confirmed=confirmed)]
    cases += [_case(8, False), _case(9, True)]  # added later, unconfirmed
    after = [sc["name"] for sc in lb.select_score_set(cases, confirmed=confirmed)]
    assert after == full == ["c0", "c1", "c2", "c5", "c6"]


def test_score_set_is_per_kind_and_skips_retired_and_keeps_old_format_cases():
    cases = [_case(n, False, "a") for n in range(5)] + [_case(n + 10, False, "b") for n in range(2)]
    cases[4]["retired"] = True
    cases.append({"name": "legacy"})
    assert [sc["name"] for sc in lb.select_score_set(cases)] == ["c1", "c2", "c3", "c10", "c11", "legacy"]


def test_a_learning_apply_scores_the_capped_set(tmp_path, monkeypatch):
    repo, sha = make_apply_history(tmp_path)
    seen = {}

    def fake_runner(repo_dir, eval_file=None, score_set=False, partial=False):
        seen["score_set"], seen["partial"] = score_set, partial
        return lambda skill, rev, timeout=None: 80

    monkeypatch.setattr(lb, "default_runner", fake_runner)
    lb.score_commit("alpha", sha, str(repo), state_path=tmp_path / "b.json")
    assert seen == {"score_set": True, "partial": True}


def test_confirmed_source_ids_reads_confidence(tmp_path):
    f = tmp_path / "u.jsonl"
    f.write_text(json.dumps({"id": "L1", "confidence": "confirmed"}) + "\nnot json\n"
                 + json.dumps({"id": "L2", "confidence": "candidate"}) + "\n")
    assert lb.confirmed_source_ids(f) == {"L1"}


# --- a session base, partial results ---------------------------------------------------------------------------------

def test_a_session_base_is_the_before_rev_and_is_stored(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    path = tmp_path / "benchmarks.json"
    path.write_text(json.dumps({"prs": {}, "thresholds": {"alpha": {"threshold": 16, "scores": [80, 82, 88],
                                                                    "scenario_count": 2}}}))
    factory = SequenceFactory([90, 92])
    record = lb.score_commit("alpha", sha, str(repo), runner_factory=factory, state_path=path, base="abc1234")
    assert factory.revs == ["abc1234", sha] and record["base"] == "abc1234" and record["delta"] == 2


def results(*cases, usage_limit=False):
    """A scripted_results dict: each case is (id, outcome) with outcome True/False or None (unfinished)."""
    out = []
    for cid, ok in cases:
        assertion = {"correction_kind": None}
        if ok is not None:
            assertion["result"] = ok
        out.append({"id": cid, "assertions": [assertion]})
    return {"cases": out, "applicable": {None}, "usage_limit": usage_limit}


def test_partial_compare_scores_only_the_cases_finished_in_both_runs():
    ids = [f"c{i}" for i in range(10)]
    before = results(*[(cid, True) for cid in ids[:9]], (ids[9], None))
    after = results((ids[0], None), *[(cid, cid != "c1") for cid in ids[1:]])
    paired = lb.partial_compare(before, after)
    # shared finished cases: c1..c8. before passes all 8, after fails c1.
    assert paired == {"before": 100.0, "after": 87.5, "cases_scored": 8, "cases_total": 10}


def test_partial_compare_below_the_coverage_bar_is_an_error_naming_the_usage_limit():
    before = results(*[(f"c{i}", True) for i in range(10)])
    after = results(*[(f"c{i}", True if i < 5 else None) for i in range(10)], usage_limit=True)
    with pytest.raises(RuntimeError, match=r"incomplete, 5 of 10 test cases finished in both runs \(stopped at the usage limit\)"):
        lb.partial_compare(before, after)


def test_score_commit_with_partial_runs_stores_the_coverage(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    path = tmp_path / "benchmarks.json"
    path.write_text(json.dumps({"prs": {}, "thresholds": {"alpha": {"threshold": 5, "scores": [80, 80, 80],
                                                                    "scenario_count": 2}}}))
    runs = {True: results(*[(f"c{i}", True) for i in range(9)], ("c9", None)),
            False: results(*[(f"c{i}", True) for i in range(10)])}

    def factory(repo_dir, eval_file):
        return lambda skill, rev, timeout=None: runs[rev.endswith("^")]

    record = lb.score_commit("alpha", sha, str(repo), runner_factory=factory, state_path=path)
    assert record["status"] == "scored" and (record["before"], record["after"]) == (100.0, 100.0)
    assert (record["cases_scored"], record["cases_total"]) == (9, 10)


def test_a_before_run_stopped_at_the_usage_limit_starts_no_after_run(tmp_path):
    repo, sha = make_apply_history(tmp_path)
    path = tmp_path / "benchmarks.json"
    path.write_text(json.dumps({"prs": {}, "thresholds": {"alpha": {"threshold": 5, "scores": [80, 80, 80],
                                                                    "scenario_count": 2}}}))
    revs = []

    def factory(repo_dir, eval_file):
        def run(skill, rev, timeout=None):
            revs.append(rev)
            return results(*[(f"c{i}", None) for i in range(10)], usage_limit=True)
        return run

    record = lb.score_commit("alpha", sha, str(repo), runner_factory=factory, state_path=path)
    assert record["status"] == "error" and "usage limit" in record["error"] and revs == [sha + "^"]


def test_commit_cli_passes_the_base_and_holds_the_run_lock(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(lb.config, "scorable", lambda skill, root: True)
    monkeypatch.setattr(lb, "score_commit", lambda skill, sha, repo, base=None: seen.append((skill, sha, base)) or
                        {"target": skill, "status": "unscored"})
    assert lb.main(["commit", "alpha", "abcdef1", "--base", "1234567"]) == 0
    assert seen == [("alpha", "abcdef1", "1234567")]
    assert (Path(lb.config.state_dir()) / (lb.config.BENCHMARK_RUN_LOCK + ".lock")).exists()
