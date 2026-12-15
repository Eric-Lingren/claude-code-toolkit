"""fix_commit_matcher: temp repo, fake model. No real model is called."""
import importlib.util
import json
import os
import stat
import subprocess
from pathlib import Path

d = Path(__file__).resolve().parent.parent / "learnings-lane"


def load(name):
    spec = importlib.util.spec_from_file_location(name + "_t", d / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


fcm = load("fix_commit_matcher")
SKILL = "demo"
LESSON = "Always validate the seed before any other work"


def git(repo, *a):
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)


def head(repo):
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def make_repo(tmp_path):
    repo = tmp_path / "repo"
    f = repo / "claude-code-shared" / "skills" / SKILL / "SKILL.md"
    f.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    f.write_text("intro\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    f.write_text("intro\nunrelated tweak line\n")
    git(repo, "commit", "-qam", "tweak")
    f.write_text("intro\nunrelated tweak line\n" + LESSON + "\n")
    git(repo, "commit", "-qam", "add validation")
    return repo


def fake_matcher(request):
    """Proposes the commit whose diff adds the lesson text; null otherwise."""
    lesson = request["learning"]["lesson"]
    for c in request["commits"]:
        if "+" + lesson in c["diff"]:
            return {"commit": c["sha"], "reason": "adds the lesson", "confidence": "high"}
    return {"commit": None, "reason": "none", "confidence": "low"}


def rows():
    return [
        {"id": "r1", "improves": SKILL, "status": "captured", "lesson": LESSON, "fix": "f"},
        {"id": "r2", "improves": SKILL, "lesson": "Never ship the moon", "fix": "f"},
        {"id": "r3", "improves": SKILL, "status": "applied", "lesson": LESSON, "fix": "f"},
        {"id": "r4", "improves": "other", "status": "captured", "lesson": LESSON, "fix": "f"},
    ]


def test_commit_adding_lesson_proposed_and_other_not(tmp_path):
    repo = make_repo(tmp_path)
    res = fcm.propose(SKILL, rows(), repo, fake_matcher)
    assert [p["id"] for p in res["proposals"]] == ["r1"]
    assert res["proposals"][0]["commit"] == head(repo)
    assert set(res["proposals"][0]) == {"id", "commit", "reason", "confidence"}
    assert res["no_candidate"] == ["r2"]  # applied row and other skill's row are not considered


def test_unknown_commit_from_model_is_no_candidate(tmp_path):
    repo = make_repo(tmp_path)
    res = fcm.propose(SKILL, rows(), repo, lambda req: {"commit": "deadbeef", "reason": "x", "confidence": "high"})
    assert res["proposals"] == []


def test_no_learnings_row_written_without_approval(tmp_path):
    repo = make_repo(tmp_path)
    learnings = tmp_path / "unified-learnings.jsonl"
    learnings.write_text("".join(json.dumps(r) + "\n" for r in rows()))
    before = learnings.read_text()
    res = fcm.propose(SKILL, rows(), repo, fake_matcher)
    calls = []
    assert fcm.apply_proposals(res, [], False, runner=lambda *a, **k: calls.append(a)) == []
    assert calls == [] and learnings.read_text() == before
    ok = subprocess.CompletedProcess([], 0, "", "")
    assert fcm.apply_proposals(res, ["r1"], False, runner=lambda cmd, **k: (calls.append(cmd), ok)[1]) == ["r1"]
    assert calls[0][1].endswith("update-learning.py") and calls[0][calls[0].index("--id") + 1] == "r1"
    assert calls[0][calls[0].index("--merged-sha") + 1] == head(repo)


def test_cli_propose_writes_proposal_file_not_learnings(tmp_path, monkeypatch, capsys):
    repo = make_repo(tmp_path)
    learnings = tmp_path / "unified-learnings.jsonl"
    learnings.write_text("".join(json.dumps(r) + "\n" for r in rows()))
    before = learnings.read_text()
    monkeypatch.setattr(fcm, "make_matcher", lambda: fake_matcher)
    out = tmp_path / "proposal.json"
    assert fcm.main(["propose", SKILL, "--out", str(out), "--learnings", str(learnings), "--repo", str(repo)]) == 0
    assert json.loads(out.read_text())["proposals"][0]["id"] == "r1"
    assert learnings.read_text() == before
    assert "1 proposals, 1 rows with no candidate" in capsys.readouterr().out
    assert fcm.main(["propose", SKILL, "--out", str(learnings), "--learnings", str(learnings), "--repo", str(repo)]) == 1


def test_model_call_uses_step_model_and_logs_cost_with_model(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    sha = head(repo)
    log = tmp_path / "args.txt"
    fake = tmp_path / "fakeclaude"
    fake.write_text("#!/bin/sh\necho \"$@\" >> %s\ncat >/dev/null\n"
                    "echo '{\"type\":\"result\",\"total_cost_usd\":0.01,\"result\":\"{\\\"commit\\\": \\\"%s\\\", \\\"reason\\\": \\\"r\\\", \\\"confidence\\\": \\\"high\\\"}\"}'\n" % (log, sha))
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    cost = tmp_path / "cost.jsonl"
    monkeypatch.setenv("CLAUDE_BIN", str(fake))
    monkeypatch.setenv("LANE_COST_FILE", str(cost))
    res = fcm.propose(SKILL, rows()[:1], repo, fcm.make_matcher())
    model = fcm.config.FIX_COMMIT_MATCHER_MODEL
    assert res["proposals"][0]["commit"] == sha and res["model"] == model
    assert f"--model {model}" in log.read_text()
    rec = json.loads(cost.read_text().splitlines()[0])
    assert rec["model"] == model and rec["usd"] == 0.01


def dated_commit(repo, text, subject, when):
    """Append a line to the skill file and commit it with a fixed committer date."""
    f = repo / "claude-code-shared" / "skills" / SKILL / "SKILL.md"
    f.write_text(f.read_text() + text + "\n")
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", subject],
                   check=True, capture_output=True, env={**os.environ, "GIT_COMMITTER_DATE": when})
    return head(repo)


def make_dated_repo(tmp_path):
    """init (Jan 1), then a lesson commit on Mar 1 and an unrelated one on Jun 1."""
    repo = tmp_path / "repo"
    f = repo / "claude-code-shared" / "skills" / SKILL / "SKILL.md"
    f.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    f.write_text("intro\n")
    git(repo, "add", "-A")
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"],
                   check=True, capture_output=True, env={**os.environ, "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z"})
    fix = dated_commit(repo, LESSON, "add validation", "2026-03-01T00:00:00Z")
    later = dated_commit(repo, "unrelated", "tweak", "2026-06-01T00:00:00Z")
    return repo, fix, later


def recording(matcher):
    """Wrap a matcher so each request's commit shas are recorded."""
    seen = []

    def run(request):
        seen.append([c["sha"] for c in request["commits"]])
        return matcher(request)
    return run, seen


def captured_row(when):
    return {"id": "r1", "improves": SKILL, "status": "captured", "lesson": LESSON, "fix": "f", "timestamp": when}


def test_a_commit_older_than_the_learning_is_never_sent(tmp_path):
    repo, fix, later = make_dated_repo(tmp_path)
    matcher, seen = recording(fake_matcher)
    res = fcm.propose(SKILL, [captured_row("2026-04-01T00:00:00Z")], repo, matcher)
    assert seen == [[later]] and res["proposals"] == [] and res["no_candidate"] == ["r1"]


def test_no_model_call_when_no_commit_follows_the_learning(tmp_path):
    repo, _, _ = make_dated_repo(tmp_path)
    matcher, seen = recording(fake_matcher)
    res = fcm.propose(SKILL, [captured_row("2026-07-01T00:00:00Z")], repo, matcher)
    assert seen == [] and res["no_candidate"] == ["r1"]


def test_the_earliest_commits_after_capture_are_sent_when_capped(tmp_path, monkeypatch):
    repo, fix, _ = make_dated_repo(tmp_path)
    monkeypatch.setattr(fcm.config, "FIX_COMMIT_MAX_COMMITS", 1)
    matcher, seen = recording(fake_matcher)
    res = fcm.propose(SKILL, [captured_row("2026-02-01T00:00:00Z")], repo, matcher)
    assert seen == [[fix]] and res["proposals"][0]["commit"] == fix


def test_a_row_with_no_timestamp_still_gets_the_newest_commits(tmp_path):
    repo, fix, later = make_dated_repo(tmp_path)
    matcher, seen = recording(fake_matcher)
    fcm.propose(SKILL, [{**captured_row(None), "timestamp": "not a time"}], repo, matcher)
    assert seen[0][:2] == [later, fix]


def test_the_model_sees_only_added_lines_and_no_dates(tmp_path):
    repo, fix, _ = make_dated_repo(tmp_path)
    requests = []
    fcm.propose(SKILL, [captured_row("2026-02-01T00:00:00Z")], repo, lambda req: requests.append(req) or {})
    sent = {c["sha"]: c for c in requests[0]["commits"]}
    assert set(sent[fix]) == {"sha", "subject", "diff"}
    lines = sent[fix]["diff"].splitlines()
    assert "+" + LESSON in lines and all(line.startswith("+") for line in lines)


def test_a_proposal_on_a_pr_squash_commit_is_flagged(tmp_path, capsys, monkeypatch):
    repo, _, _ = make_dated_repo(tmp_path)
    squash = dated_commit(repo, "Never ship the moon", "Ship the moon guard (#161)", "2026-08-01T00:00:00Z")
    row = {**captured_row("2026-07-01T00:00:00Z"), "lesson": "Never ship the moon"}
    res = fcm.propose(SKILL, [row], repo, fake_matcher)
    assert res["proposals"][0]["commit"] == squash and res["proposals"][0]["squash_pr"] == 161
    learnings = tmp_path / "unified-learnings.jsonl"
    learnings.write_text(json.dumps(row) + "\n")
    monkeypatch.setattr(fcm, "make_matcher", lambda: fake_matcher)
    out = tmp_path / "proposal.json"
    assert fcm.main(["propose", SKILL, "--out", str(out), "--learnings", str(learnings), "--repo", str(repo)]) == 0
    assert "1 proposals point at a PR squash commit" in capsys.readouterr().out


def test_a_merge_commit_with_a_pr_suffix_is_not_flagged():
    assert fcm.squash_pr({"subject": "Merge (#12)", "parents": 2}) is None
    assert fcm.squash_pr({"subject": "Fix thing (#12)", "parents": 1}) == 12
    assert fcm.squash_pr({"subject": "Fix thing", "parents": 1}) is None
