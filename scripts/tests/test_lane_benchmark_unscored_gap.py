"""lane_benchmark gap: a PR applied in a pass that dies before step 5b (benchmark) is never scored later.

Decision (T-0433): documented, not fixed. candidates() takes a merged lane PR only when this pass's write-back
applied it (fresh) or a prior record (error/deferred) exists. A pass that dies before 5b writes no record, so the
next pass has applied_ids without that PR and no prior: it is skipped. A retry needs a pending record written at
write-back time (no code writes one now), and widening candidates() to every unrecorded merged PR would score all history.
The first test states the desired behavior and is xfail(strict): it XPASSes (fails the suite) once a
pending-record mechanism lands, prompting removal of the marker.
"""
import pytest
from test_lane_benchmark import Runner, pr, run


@pytest.mark.xfail(strict=True, reason="known gap T-0433: no pending record is written before step 5b")
def test_pr_applied_in_pass_that_skipped_5b_is_scored_next_pass(tmp_path):
    listing = [pr(1, "alpha", ids=("L1",))]
    r = Runner()
    # pass 1: write-back applied L1 but the pass died before 5b, so run() was never called (no state file).
    assert not (tmp_path / "benchmarks.json").exists()
    # pass 2: write-back applied nothing new, so applied_ids no longer names L1.
    out = run(listing, r, tmp_path, applied=())
    assert [x["pr"] for x in out["records"]] == [1]


def test_same_pr_is_scored_when_pass_that_applied_it_reaches_5b(tmp_path):
    r = Runner(before=70, after=80)
    out = run([pr(1, "alpha", ids=("L1",))], r, tmp_path, applied=("L1",))
    assert [x["pr"] for x in out["records"]] == [1]
    assert len(r.calls) == 2


def test_deferred_pr_is_retried_but_unrecorded_pr_is_not(tmp_path):
    listing = [pr(1, "alpha", ids=("L1",)), pr(2, "beta", sha="b" * 40, ids=("L2",))]
    r = Runner()
    # pass 1 reaches 5b with a cap of 1: PR 1 scored, PR 2 deferred (recorded).
    out1 = run(listing, r, tmp_path, applied=("L1", "L2"), max_per_pass=1)
    assert [x["pr"] for x in out1["records"]] == [1] and out1["deferred"] == [2]
    # pass 2 applies nothing: the deferred PR is scored, the scored one is not repeated.
    out2 = run(listing, r, tmp_path, applied=())
    assert [x["pr"] for x in out2["records"]] == [2]
