"""lane_benchmark: improve-skill-benchmarks before/after a lane PR merges, score drop flagged with a revert path.

The benchmark runner is always a stub here: nothing in this file runs a model, gh or the real benchmark.
Covers the module (record per merged target, drop flagged with a revert path, no drop no revert, dedupe,
unscored and failing runs) and the kick digest/notification wiring.
"""
import importlib.util
import json
import shlex
from pathlib import Path

import pytest

import lane_wb_support as support


LANE = Path(__file__).resolve().parent.parent / "learnings-lane"


def test_save_changed_keeps_concurrent_commit_and_pr_records(tmp_path):
    state = tmp_path / "benchmarks.json"
    lb._save(state, {"1": {"status": "scored"}})
    snapshot = lb._load(state)
    lb._store_commit(state, "abc", {"status": "scored"})  # concurrent writer lands after the snapshot
    lb._save(state, dict(snapshot, **{"2": {"status": "scored"}}), changed={"2": {"status": "scored"}})
    assert set(lb._load(state)) == {"1", "2"}
    assert "abc" in lb.load_commit_records(state)


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, LANE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


lb = _load("lane_benchmark_under_test", "lane_benchmark.py")
SHA = "a" * 40


def pr(number, target="alpha", state="MERGED", sha=SHA, ids=("L1",), **kw):
    p = {"number": number, "state": state, "head_branch": f"learnings-lane/{target}",
         "url": f"https://example/pr/{number}", "merge_sha": sha, "labels": ["learnings-lane"],
         "commit_messages": [f"fix: x\n\nLearning-Ids: {','.join(ids)}"], "commits": []}
    p.update(kw)
    return p


class Runner:
    """Stub benchmark runner: scores keyed by 'before' (rev ends in ^) or 'after'; records every call."""

    def __init__(self, before=80, after=80, raises=None):
        self.scores = {"before": before, "after": after}
        self.raises = raises
        self.calls = []
        self.timeouts = []

    def __call__(self, skill, rev, timeout=None):
        self.timeouts.append(timeout)
        self.calls.append((skill, rev))
        if self.raises:
            raise self.raises
        return self.scores["before" if rev.endswith("^") else "after"]


def run(listing, runner, tmp_path, applied=("L1",), **kw):
    kw.setdefault("skill_exists", lambda target: target != "lane-scripts")
    kw.setdefault("find_change_id", lambda sha: None)
    kw.setdefault("merge_parents", lambda sha: 1)
    return lb.run(listing, applied, runner, state_path=tmp_path / "benchmarks.json", **kw)


# --- before/after scores are recorded per merged target ----------------------------------------------------------

def test_before_and_after_scores_recorded_per_merged_target(tmp_path):
    runner = Runner(before=70, after=85)
    out = run([pr(1, "alpha", sha="a" * 40, ids=("L1",)), pr(2, "beta", sha="b" * 40, ids=("L2",))], runner, tmp_path,
              applied=("L1", "L2"))
    assert sorted(runner.calls) == sorted([("alpha", "a" * 40 + "^"), ("alpha", "a" * 40),
                                      ("beta", "b" * 40 + "^"), ("beta", "b" * 40)])
    recs = {x["target"]: x for x in out["records"]}
    assert recs["alpha"]["before"] == 70 and recs["alpha"]["after"] == 85 and recs["alpha"]["delta"] == 15
    assert recs["alpha"]["pr"] == 1 and recs["alpha"]["merge_sha"] == "a" * 40
    assert recs["beta"]["pr"] == 2
    saved = json.loads((tmp_path / "benchmarks.json").read_text())
    assert saved["prs"]["1"]["before"] == 70 and saved["prs"]["2"]["after"] == 85


def test_before_is_scored_at_the_parent_of_the_merge_commit(tmp_path):
    runner = Runner()
    run([pr(1)], runner, tmp_path)
    assert runner.calls[0] == ("alpha", SHA + "^") and runner.calls[1] == ("alpha", SHA)


def test_improvement_is_recorded_and_digest_shows_it(tmp_path):
    out = run([pr(1)], Runner(before=70, after=85), tmp_path)
    lines = "\n".join(lb.render(out["records"]))
    assert "alpha" in lines and "70" in lines and "85" in lines and "#1" in lines
    assert "SCORE DROP" not in lines


def test_only_prs_merged_this_pass_are_scored(tmp_path):
    runner = Runner()
    listing = [pr(1, state="OPEN", sha=None), pr(2, state="CLOSED", sha=None), pr(3, ids=("OLD",))]
    out = run(listing, runner, tmp_path, applied=("L1",))  # PR 3's learning was not applied by this pass's write-back
    assert runner.calls == [] and out["records"] == []


def test_non_skill_targets_and_foreign_branches_are_skipped(tmp_path):
    runner = Runner()
    listing = [pr(1, "lane-scripts"), pr(2, head_branch="feature/x")]
    out = run(listing, runner, tmp_path)
    assert runner.calls == [] and out["records"] == []


def test_a_pr_is_scored_once(tmp_path):
    runner = Runner()
    run([pr(1)], runner, tmp_path)
    n = len(runner.calls)
    out = run([pr(1)], runner, tmp_path)
    assert len(runner.calls) == n and out["records"] == []


# --- a score drop is flagged in the digest and produces a revert path --------------------------------------------

def test_drop_is_flagged_with_a_revert_command(tmp_path):
    out = run([pr(7)], Runner(before=82, after=70), tmp_path)
    rec = out["records"][0]
    assert rec["dropped"] is True and rec["delta"] == -12
    assert rec["revert"]["kind"] == "git-revert"
    assert f"lane-revert-pr.sh 7 alpha {SHA}" in rec["revert"]["command"]
    lines = "\n".join(lb.render(out["records"]))
    assert "SCORE DROP" in lines and "alpha" in lines and "82" in lines and "70" in lines
    assert rec["revert"]["command"] in lines and "https://example/pr/7" in lines


def test_revert_of_a_two_parent_merge_names_the_mainline(tmp_path):
    out = run([pr(7)], Runner(before=82, after=60), tmp_path, merge_parents=lambda sha: 2)
    assert out["records"][0]["revert"]["command"].endswith(f"{SHA} --url https://example/pr/7 --mainline")


def test_revert_prefers_change_revert_when_a_change_record_exists(tmp_path):
    out = run([pr(7)], Runner(before=82, after=60), tmp_path, find_change_id=lambda sha: "chg-0123456789ab")
    rv = out["records"][0]["revert"]
    assert rv["kind"] == "change-revert"
    assert rv["command"].endswith("attribution/change-revert.sh chg-0123456789ab")


def test_revert_path_never_merges(tmp_path):
    for n, finder in enumerate((lambda sha: None, lambda sha: "chg-0123456789ab")):
        out = run([pr(7)], Runner(before=82, after=60), tmp_path / str(n), find_change_id=finder)
        cmd = out["records"][0]["revert"]["command"]
        assert "pr merge" not in cmd and "--auto" not in cmd and "--admin" not in cmd


def test_revert_pr_is_a_draft_when_the_command_opens_one(tmp_path):
    src = (Path(lb.__file__).parent / "lane-revert-pr.sh").read_text()
    assert "gh pr create --draft" in src and "pr merge" not in src


@pytest.mark.parametrize("args", [["x", "alpha", "abc1234"], ["7", "al pha", "abc1234"], ["7", "alpha", "abc; ls"], ["7"]])
def test_revert_script_rejects_bad_args(args):
    import subprocess
    script = Path(lb.__file__).parent / "lane-revert-pr.sh"
    runner = subprocess.run([str(script), *args], capture_output=True, text=True)
    assert runner.returncode == 2


def test_revert_command_quotes_ids():
    evil = "abc; touch /tmp/pwn"
    cmd = lb.revert_path(7, "alpha", evil, None, None, 1)["command"]
    assert shlex.split(cmd)[3] == evil and "'" in cmd
    cmd = lb.revert_path(7, "alpha", SHA, None, "chg-1; echo pwn", 1)["command"]
    assert shlex.split(cmd)[1] == "chg-1; echo pwn"


def test_drop_within_noise_is_not_flagged(tmp_path):
    within = lb.config.BENCHMARK_DROP_POINTS - 1
    out = run([pr(7)], Runner(before=80, after=80 - within), tmp_path)
    assert out["records"][0]["dropped"] is False and out["records"][0]["revert"] is None


def test_drop_at_the_threshold_is_flagged(tmp_path):
    out = run([pr(7)], Runner(before=80, after=80 - lb.config.BENCHMARK_DROP_POINTS), tmp_path)
    assert out["records"][0]["dropped"] is True


# --- no drop produces no revert action ---------------------------------------------------------------------------

@pytest.mark.parametrize("before,after", [(80, 80), (80, 95), (80, 79)])
def test_no_drop_means_no_revert_action(tmp_path, before, after):
    out = run([pr(7)], Runner(before=before, after=after), tmp_path)
    rec = out["records"][0]
    assert rec["dropped"] is False and rec["revert"] is None
    lines = "\n".join(lb.render(out["records"]))
    assert "revert" not in lines.lower() and "SCORE DROP" not in lines


# --- unscored and failing runs -----------------------------------------------------------------------------------

def test_unscored_target_has_no_drop_and_no_revert(tmp_path):
    out = run([pr(7)], Runner(before=None, after=None), tmp_path)
    rec = out["records"][0]
    assert rec["status"] == "unscored" and rec["dropped"] is False and rec["revert"] is None
    assert "not scored" in "\n".join(lb.render(out["records"]))


def test_runner_failure_is_reported_and_other_targets_carry_on(tmp_path):
    class Flaky(Runner):
        def __call__(self, skill, rev, timeout=None):
            if skill == "alpha":
                raise RuntimeError("claude exited 1")
            return super().__call__(skill, rev)

    out = run([pr(1, "alpha", ids=("L1",)), pr(2, "beta", sha="b" * 40, ids=("L2",))], Flaky(), tmp_path,
              applied=("L1", "L2"))
    assert [x["target"] for x in out["records"]] == ["beta"]
    assert any("alpha" in e and "claude exited 1" in e for e in out["errors"])


def test_failed_run_is_retried_on_a_later_pass(tmp_path):
    run([pr(1)], Runner(raises=RuntimeError("down")), tmp_path)
    runner = Runner(before=80, after=60)
    out = run([pr(1)], runner, tmp_path, applied=())  # write-back applies a PR once; the retry comes from the error record
    assert len(out["records"]) == 1 and out["records"][0]["dropped"] is True


def test_failed_run_stops_being_retried_after_the_attempt_cap(tmp_path):
    runner = Runner(raises=RuntimeError("down"))
    for _ in range(lb.MAX_ATTEMPTS + 3):
        run([pr(1)], runner, tmp_path, applied=("L1",))
    assert len(runner.calls) == lb.MAX_ATTEMPTS  # the "before" call raises each time, so one call per attempt


def _many(n):
    return [pr(i, f"t{i}", sha=chr(ord("a") + i) * 40, ids=(f"L{i}",)) for i in range(1, n + 1)], \
        tuple(f"L{i}" for i in range(1, n + 1))


def test_pass_scores_at_most_max_benchmarks_per_pass(tmp_path):
    listing, applied = _many(lb.config.MAX_BENCHMARKS_PER_PASS + 2)
    runner = Runner()
    out = run(listing, runner, tmp_path, applied=applied)
    assert len(out["records"]) == lb.config.MAX_BENCHMARKS_PER_PASS
    assert len(runner.calls) == 2 * lb.config.MAX_BENCHMARKS_PER_PASS
    assert len(out["deferred"]) == 2


def test_deferred_prs_are_scored_on_a_later_pass(tmp_path):
    listing, applied = _many(lb.config.MAX_BENCHMARKS_PER_PASS + 1)
    run(listing, Runner(), tmp_path, applied=applied)
    runner = Runner()
    out = run(listing, runner, tmp_path, applied=())  # applied ids are per-pass; the deferred record carries the PR over
    assert [x["pr"] for x in out["records"]] == [lb.config.MAX_BENCHMARKS_PER_PASS + 1]
    assert out["deferred"] == []
    third = Runner()
    assert run(listing, third, tmp_path, applied=())["records"] == [] and third.calls == []


def test_deferral_does_not_use_up_the_attempt_cap(tmp_path):
    listing, applied = _many(lb.config.MAX_BENCHMARKS_PER_PASS + 1)
    for _ in range(lb.MAX_ATTEMPTS + 2):
        run(listing, Runner(), tmp_path, applied=applied, max_per_pass=0)
    saved = json.loads((tmp_path / "benchmarks.json").read_text())["prs"]
    assert all(v["status"] == "deferred" and v["attempts"] == 0 for v in saved.values())
    out = run(listing, Runner(), tmp_path, applied=(), max_per_pass=10)
    assert len(out["records"]) == len(listing)


def test_pass_stops_starting_prs_once_the_time_budget_is_spent(tmp_path):
    listing, applied = _many(3)
    now = [0.0]

    class Slow(Runner):
        def __call__(self, skill, rev, timeout=None):
            now[0] += 1000  # each run takes 1000s
            return super().__call__(skill, rev, timeout)

    runner = Slow()
    out = run(listing, runner, tmp_path, applied=applied, max_per_pass=10, budget_seconds=1500, clock=lambda: now[0])
    # first PR starts at 0 and ends at 2000 (over budget): the next PR is not started
    assert len(out["records"]) == 1 and len(runner.calls) == 2
    assert len(out["deferred"]) == 2


def test_each_run_timeout_is_capped_by_the_budget_left(tmp_path):
    listing, applied = _many(1)
    now = [0.0]

    class Slow(Runner):
        def __call__(self, skill, rev, timeout=None):
            now[0] += 1000
            return super().__call__(skill, rev, timeout)

    runner = Slow()
    run(listing, runner, tmp_path, applied=applied, budget_seconds=1500, clock=lambda: now[0])
    assert runner.timeouts == [1500, lb.MIN_RUN_SECONDS if 500 < lb.MIN_RUN_SECONDS else 500]
    assert all(t <= lb.config.BENCHMARK_TIMEOUT_SECONDS for t in runner.timeouts)


def test_state_file_is_private_and_bounded(tmp_path):
    state = tmp_path / "benchmarks.json"
    for n in range(1, lb.config.BENCHMARK_RECORDS_CAP + 6):
        lb.run([pr(n, ids=(f"L{n}",))], [f"L{n}"], Runner(), state_path=state, skill_exists=lambda target: True,
               find_change_id=lambda stubs: None, merge_parents=lambda stubs: 1)
    saved = json.loads(state.read_text())["prs"]
    assert len(saved) == lb.config.BENCHMARK_RECORDS_CAP
    assert str(lb.config.BENCHMARK_RECORDS_CAP + 5) in saved and "1" not in saved
    assert (state.stat().st_mode & 0o077) == 0


def test_render_empty_is_silent():
    assert lb.render([]) == []


# --- the default runner never runs a model for a skill without a benchmark definition ------------------------------

def test_default_runner_skips_a_skill_with_no_benchmark_definition(tmp_path):
    runner = lb.default_runner(tmp_path)
    assert runner("no-such-skill-xyz", "HEAD") is None


# --- kick wiring: digest, notification, no benchmark in a dry run ------------------------------------------------


# --- default (real) find_change_id / merge_parents: tmp git repo, no stubs ----------------------------------------

def _git(repo, *args):
    import subprocess
    p = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                       capture_output=True, text=True, check=True)
    return p.stdout.strip()


def _merge_repo(tmp_path):
    """Repo whose HEAD is a real two-parent merge commit; (repo, merge_sha, plain_sha)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("a")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "switch", "-qc", "side")
    (repo / "b.txt").write_text("b")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "side")
    _git(repo, "switch", "-q", "main")
    (repo / "c.txt").write_text("c")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "main work")
    plain = _git(repo, "rev-parse", "HEAD")
    _git(repo, "merge", "--no-ff", "-qm", "merge side", "side")
    return repo, _git(repo, "rev-parse", "HEAD"), plain


def test_default_merge_parents_counts_real_parents(tmp_path):
    repo, merge, plain = _merge_repo(tmp_path)
    parents = lb.default_merge_parents(str(repo))
    assert parents(merge) == 2
    assert parents(plain) == 1
    assert parents("0" * 40) == 1  # unknown sha: falls back to 1


def test_default_find_change_id_matches_record_by_merged_sha(tmp_path):
    folder = tmp_path / "repo" / "attribution" / "change-records"
    folder.mkdir(parents=True)
    (folder / "chg-bad.json").write_text("{not json")
    (folder / "chg-other.json").write_text(json.dumps({"change_id": "chg-other", "merged_sha": "b" * 40}))
    (folder / "chg-hit.json").write_text(json.dumps({"change_id": "chg-hit", "merged_sha": SHA}))
    find = lb.default_find_change_id(str(tmp_path / "repo"))
    assert find(SHA) == "chg-hit"
    assert find("c" * 40) is None


def test_run_default_effects_choose_change_revert_when_record_matches(tmp_path):
    repo, merge, _ = _merge_repo(tmp_path)
    folder = repo / "attribution" / "change-records"
    folder.mkdir(parents=True)
    (folder / "chg-1.json").write_text(json.dumps({"change_id": "chg-1", "merged_sha": merge}))
    out = lb.run([pr(7, sha=merge)], ["L1"], Runner(before=90, after=70), state_path=tmp_path / "s.json",
                 skill_exists=lambda target: True, repo=str(repo))
    rev = out["records"][0]["revert"]
    assert rev["kind"] == "change-revert" and "chg-1" in rev["command"]


def test_run_default_effects_git_revert_uses_mainline_for_two_parent_merge(tmp_path):
    repo, merge, plain = _merge_repo(tmp_path)
    out = lb.run([pr(7, sha=merge)], ["L1"], Runner(before=90, after=70), state_path=tmp_path / "s.json",
                 skill_exists=lambda target: True, repo=str(repo))
    rev = out["records"][0]["revert"]
    assert rev["kind"] == "git-revert" and f"{merge} --url" in rev["command"] and "--mainline" in rev["command"]
    out = lb.run([pr(8, sha=plain)], ["L1"], Runner(before=90, after=70), state_path=tmp_path / "s2.json",
                 skill_exists=lambda target: True, repo=str(repo))
    rev = out["records"][0]["revert"]
    assert rev["kind"] == "git-revert" and "--mainline" not in rev["command"]


