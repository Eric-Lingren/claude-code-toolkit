"""admission_gate: fail-before / pass-after. The runner is a stub; no model is called."""
import importlib.util
from pathlib import Path

import pytest

from main_repo import git, init_main_repo

d = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("admission_gate_t", d / "admission_gate.py")
ag = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ag)


@pytest.fixture
def every_commit_exists(monkeypatch):
    """For tests that name made-up commits; the temp-repo tests do not use it."""
    monkeypatch.setattr(ag, "commit_exists", lambda sha: True)


def stub(results):
    calls = []

    def runner(case, ref):
        calls.append(ref)
        return results[ref]
    runner.calls = calls
    return runner


def test_fails_before_passes_after_is_admitted():
    r = stub({"abc^": False, "abc": True})
    out = ag.admit({"name": "c"}, {"merged_sha": "abc"}, r)
    assert out["admitted"] and out["verdict"] == "admitted"
    assert r.calls == ["abc^", "abc"]


def test_passes_both_times_is_returned_for_redraft():
    out = ag.admit({}, {"merged_sha": "abc"}, stub({"abc^": True, "abc": True}))
    assert not out["admitted"] and out["verdict"] == "redraft"


def test_before_pass_stops_without_after_run():
    r = stub({"abc^": True})
    out = ag.admit({}, {"merged_sha": "abc"}, r)
    assert out["verdict"] == "redraft" and out["after"] is None and r.calls == ["abc^"]


def test_fails_both_times_is_rejected():
    out = ag.admit({}, {"merged_sha": "abc"}, stub({"abc^": False, "abc": False}))
    assert not out["admitted"] and out["verdict"] == "rejected"


@pytest.mark.usefixtures("every_commit_exists")
def test_stale_row_uses_recorded_state():
    r = stub({"s0": False, "HEAD": True})
    out = ag.admit({}, {"dotfiles_sha": "s0"}, r)
    assert out["admitted"] and r.calls == ["s0", "HEAD"]


def test_fixing_commit_wins_over_recorded_state():
    r = stub({"abc^": False, "abc": True})
    out = ag.admit({}, {"merged_sha": "abc", "dotfiles_sha": "s0"}, r)
    assert out["admitted"] and r.calls == ["abc^", "abc"]


def test_recovered_commit_used_when_merged_sha_absent():
    assert ag.refs_for({"recovered_sha": "r1", "dotfiles_sha": "s0"}) == ("r1^", "r1")
    assert ag.refs_for({"merged_sha": "m1", "recovered_sha": "r1"}) == ("m1^", "m1")


def test_no_refs_is_unverifiable_and_runs_nothing():
    r = stub({})
    out = ag.admit({}, {}, r)
    assert not out["admitted"] and out["verdict"] == "unverifiable" and r.calls == []


@pytest.mark.usefixtures("every_commit_exists")
def test_captured_row_failing_before_and_at_head_is_open_not_counted():
    r = stub({"s0": False, "HEAD": False})
    out = ag.admit({}, {"dotfiles_sha": "s0", "status": "captured"}, r)
    assert out["verdict"] == "open" and out["admitted"] is False and out["case_type"] == "open"
    assert r.calls == ["s0", "HEAD"]


@pytest.mark.usefixtures("every_commit_exists")
def test_stale_row_failing_both_is_also_open():
    out = ag.admit({}, {"dotfiles_sha": "s0", "status": "stale"}, stub({"s0": False, "HEAD": False}))
    assert out["verdict"] == "open"


def test_fixed_row_failing_both_is_still_rejected():
    out = ag.admit({}, {"merged_sha": "abc", "dotfiles_sha": "s0", "status": "captured"}, stub({"abc^": False, "abc": False}))
    assert out["verdict"] == "rejected"


@pytest.mark.usefixtures("every_commit_exists")
def test_open_case_later_passing_after_recorded_fix_is_regression_case():
    row = {"dotfiles_sha": "s0", "status": "captured"}
    assert ag.admit({}, row, stub({"s0": False, "HEAD": False}))["case_type"] == "open"
    fixed = dict(row, status="applied", merged_sha="abc")
    out = ag.admit({}, fixed, stub({"abc^": False, "abc": True}))
    assert out["admitted"] and out["verdict"] == "admitted" and out["case_type"] == "regression"


@pytest.mark.usefixtures("every_commit_exists")
def test_case_passing_at_recorded_state_is_still_redraft():
    out = ag.admit({}, {"dotfiles_sha": "s0", "status": "captured"}, stub({"s0": True}))
    assert out["verdict"] == "redraft" and not out["admitted"]


@pytest.mark.usefixtures("every_commit_exists")
def test_group_verifiable_through_any_member():
    older = {"id": "a", "timestamp": "1", "dotfiles_sha": "s0"}
    newer = {"id": "b", "timestamp": "2"}
    assert ag.group_verifiable([older, newer]) and ag.pick_member([older, newer]) is older
    assert not ag.group_verifiable([newer]) and ag.pick_member([newer]) is None


GONE = "0" * 40


@pytest.fixture
def repo(tmp_path):
    """Temp repo with a shared commit and a HEAD commit on top; returns (exists, head, base)."""
    path = init_main_repo(tmp_path / "repo")
    base = git(path, "rev-parse", "HEAD")
    git(path, "commit", "-q", "--allow-empty", "--no-verify", "-m", "head")
    head = git(path, "rev-parse", "HEAD")
    return (lambda sha: ag.commit_exists(sha, path)), head, base


def test_default_check_looks_in_the_checkout_holding_the_script():
    assert ag.commit_exists("HEAD") and not ag.commit_exists(GONE)


def test_head_commit_present_is_used(repo):
    exists, head, base = repo
    row = {"dotfiles_sha": head, "dotfiles_base_sha": base}
    assert ag.refs_for(row, exists) == (head, "HEAD")


def test_missing_head_commit_falls_back_to_shared_commit_as_before_ref(repo):
    exists, _, base = repo
    r = stub({base: False, "HEAD": True})
    out = ag.admit({}, {"dotfiles_sha": GONE, "dotfiles_base_sha": base}, r, exists=exists)
    assert out["verdict"] == "admitted" and out["before_ref"] == base and r.calls == [base, "HEAD"]


@pytest.mark.parametrize("state", [{"dotfiles_sha": GONE, "dotfiles_base_sha": GONE}, {"dotfiles_sha": GONE}, {}])
def test_no_existing_recorded_commit_is_unverifiable(repo, state):
    exists = repo[0]
    row = dict(state, status="captured", timestamp="1")
    r = stub({})
    assert ag.admit({}, row, r, exists=exists)["verdict"] == "unverifiable" and r.calls == []
    assert not ag.verifiable(row, exists) and not ag.group_verifiable([row], exists)
    assert ag.pick_member([row], exists) is None and not ag.is_open_candidate(row, exists)


def test_fallback_row_is_verifiable_pickable_and_an_open_candidate(repo):
    exists, _, base = repo
    row = {"dotfiles_sha": GONE, "dotfiles_base_sha": base, "status": "captured"}
    assert ag.verifiable(row, exists) and ag.group_verifiable([row], exists)
    assert ag.pick_member([row], exists) is row and ag.is_open_candidate(row, exists)
    assert ag.admit({}, row, stub({base: False, "HEAD": False}), exists=exists)["verdict"] == "open"


@pytest.mark.parametrize("field", ["merged_sha", "recovered_sha"])
def test_row_with_fix_commit_ignores_both_recorded_state_fields(field):
    def exists(sha):
        raise AssertionError("recorded state must not be looked at")
    row = {field: "abc", "dotfiles_sha": "s0", "dotfiles_base_sha": "b0", "status": "captured"}
    assert ag.refs_for(row, exists) == ("abc^", "abc")
    assert ag.verifiable(row, exists) and not ag.is_open_candidate(row, exists)
    r = stub({"abc^": False, "abc": True})
    assert ag.admit({}, row, r, exists=exists)["verdict"] == "admitted" and r.calls == ["abc^", "abc"]
