"""lane_status metrics line reads small per-status counts (shared/learning_counts.py), not the whole learnings log.

The characterization test pins the learnings and PRs groups of the line against a mixed fixture. The rest cover the
state file: writers keep it current, a missing or stale file is rebuilt from the log, and lane_status never reads the
log itself on the metrics path."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from main_repo import init_main_repo

SCRIPTS = Path(__file__).resolve().parent.parent
lane_dir = SCRIPTS / "learnings-lane"
UPDATE = SCRIPTS / "learning" / "update-learning.py"
LOG = SCRIPTS / "learning" / "log-learning.py"


def _load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ls = _load(lane_dir / "lane_status.py", "lane_status_counts_test")
lc = _load(SCRIPTS / "shared" / "learning_counts.py", "learning_counts_test")

PR = "https://github.com/o/r/pull/"
ROW_ID = "11111111-2222-4333-8444-555555555555"


def row(lid, status, improves="grill-me", **extra):
    return dict({"id": lid, "status": status, "improves": improves, "timestamp": "2026-11-01T00:00:00"}, **extra)


MIXED = [row("1", "applied"), row("2", "captured"), row("3", None), row("4", "clustered:12"),
         row("5", "stale", "pr-revise"), row("6", "needs-human-review", "pr-revise"), row("7", "invalid"),
         row("8", "applied", None), row("9", "applied", "debug", merged_sha="abc123", attribution_tag={"kind": "recurrence_of", "ref": "1"}),
         row("10", "rejected", pr_url=PR + "20"), row("11", "rejected", pr_url=PR + "20"),
         row("12", "rejected", pr_url=PR + "21", pr_process_close=True), row("13", "rejected", pr_url=PR + "10"),
         row("14", "rejected"), row("15", "rejected", pr_url="")]


def record(cid, pr):
    return {"change_id": cid, "lane": "learnings", "kind": "skill", "merged_sha": cid[4:] * 3,
            "touched_units": ["skill:grill-me"], "source_refs": [f"pr:{pr}", "l-1"]}


def write_log(directory, rows):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "unified-learnings.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))


def make_repo(tmp_path, rows):
    repo = tmp_path / "repo"
    folder = repo / "attribution" / "change-records"
    folder.mkdir(parents=True)
    for rec in (record("chg-aaa111", 10), record("chg-bbb222", 11)):
        (folder / f"{rec['change_id']}.json").write_text(json.dumps(rec))
    learnings = repo / "claude-code-shared" / "learnings"
    write_log(learnings, rows)
    (repo / "claude-code-shared" / "skills" / "s").mkdir(parents=True)
    (repo / "claude-code-shared" / "skills" / "s" / "SKILL.md").write_text("a b c")
    return repo, learnings


def groups_of(repo, learnings, tmp_path):
    line = ls.metrics_line(repo, learnings_dir=learnings, state=tmp_path / "state", now="t")
    return line


EXPECTED_LINE = "metrics: applied 2, verified 1, recurred 1"


def test_characterization_counts_only_line(tmp_path):
    repo, learnings = make_repo(tmp_path, MIXED)
    assert groups_of(repo, learnings, tmp_path) == EXPECTED_LINE
    assert lc.count_rows(MIXED)["total"] == {"applied": 3, "pending": 3, "stale": 1, "needs_review": 1}


def test_line_is_identical_from_state_file_and_from_full_log(tmp_path):
    repo, learnings = make_repo(tmp_path, MIXED)
    from_log = groups_of(repo, learnings, tmp_path)           # no state file yet: rebuilt from the log
    assert (learnings / lc.STATE_NAME).exists()
    from_state = groups_of(repo, learnings, tmp_path)         # served from the state file
    assert from_state == from_log
    assert from_log == EXPECTED_LINE
    assert lc.load(learnings) == lc.count_rows(MIXED)


def test_metrics_path_does_not_read_the_log_when_state_is_current(tmp_path, monkeypatch):
    repo, learnings = make_repo(tmp_path, MIXED)
    expected = groups_of(repo, learnings, tmp_path)
    opened = []
    real_read_text, real_open = Path.read_text, Path.open

    def spy_read_text(self, *args, **kwargs):
        opened.append(self.name)
        return real_read_text(self, *args, **kwargs)

    def spy_open(self, *args, **kwargs):
        opened.append(self.name)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy_read_text)
    monkeypatch.setattr(Path, "open", spy_open)
    assert groups_of(repo, learnings, tmp_path) == expected
    assert "unified-learnings.jsonl" not in opened


def test_lane_status_source_has_no_read_jsonl_on_the_learnings_log():
    assert "read_jsonl" not in (lane_dir / "lane_status.py").read_text()


def test_missing_state_file_is_rebuilt_from_the_log(tmp_path):
    write_log(tmp_path, MIXED)
    state = tmp_path / lc.STATE_NAME
    assert not state.exists()
    counts = lc.load(tmp_path)
    assert counts == lc.count_rows(MIXED) and state.exists()
    state.write_text("not json")
    assert lc.load(tmp_path) == counts            # corrupt state: rebuilt too
    assert json.loads(state.read_text())["counts"]["total"] == counts["total"]


def test_stale_state_file_is_rebuilt(tmp_path):
    write_log(tmp_path, MIXED)
    lc.load(tmp_path)
    write_log(tmp_path, MIXED[:3])                # the log changed behind the state file's back (a pull)
    assert lc.load(tmp_path) == lc.count_rows(MIXED[:3])


def test_write_landing_during_a_rebuild_is_not_double_counted(tmp_path, monkeypatch):
    write_log(tmp_path, MIXED[:3])
    log = tmp_path / lc.LOG_NAME
    before = lc.fingerprint(log)
    added = MIXED[3]
    real_read = lc._read_rows

    def read_after_the_writer_appended(path):
        monkeypatch.setattr(lc, "_read_rows", real_read)
        with open(path, "a", encoding="utf-8") as fh:  # the writer's append lands after the reader's fingerprint
            fh.write(json.dumps(added) + "\n")
        return real_read(path)

    monkeypatch.setattr(lc, "_read_rows", read_after_the_writer_appended)
    lc.load(tmp_path)                              # a reader rebuilds across the writer's append
    lc.note_write(tmp_path, before, added=[added])  # then the writer applies its delta
    assert lc.load(tmp_path) == lc.count_rows(MIXED[:4])
    state = lc._read_state(tmp_path)
    assert state is None or state[1]["total"] == lc.count_rows(MIXED[:4])["total"]


def test_load_without_a_log_raises(tmp_path):
    with pytest.raises(OSError):
        lc.load(tmp_path)


def _env(dest):
    return dict(os.environ, LOG_LEARNING_DEST=str(dest), LOG_LEARNING_DOTFILES_DIR=str(dest))


def _log_env(dest):
    """_env for log-learning.py, which needs a repo with a main branch to stamp from."""
    repo = init_main_repo(dest.parent / f"{dest.name}-stamp-repo")
    return dict(_env(dest), LOG_LEARNING_DOTFILES_DIR=str(repo))


FULL_ROW = {
    "schema_version": "2", "id": ROW_ID, "timestamp": "2026-11-04T12:00:00Z", "type": "self", "reported_by": "debug",
    "improves": "debug", "improves_type": "skill", "cause": "general_best_practice", "cause_label": None,
    "problem": "Did X wrong.", "why_missed": "Not in SKILL.md.", "lesson": "Always do Y.", "fix": None,
    "evidence": [{"source": "transcript", "ref": "/tmp/t.md", "quote": "do Y"}], "confidence": "confirmed", "correction_kind": "unsorted",
}


def test_update_learning_updates_the_state_file(tmp_path):
    write_log(tmp_path, [FULL_ROW])
    before = lc.load(tmp_path)
    assert before["total"]["pending"] == 1
    proc = subprocess.run([sys.executable, str(UPDATE), "--id", ROW_ID, "--status", "rejected", "--reason", "no",
                           "--pr-url", PR + "7"], capture_output=True, text=True, env=_env(tmp_path))
    assert proc.returncode == 0, proc.stderr
    stored = json.loads((tmp_path / lc.STATE_NAME).read_text())
    # Stamped by the writer itself: current without any rebuild from the log.
    assert lc.fingerprint(tmp_path / "unified-learnings.jsonl") == stored["log"]
    counts = lc.load(tmp_path)
    assert counts == lc.rebuild_counts(tmp_path)
    assert counts["rejected_prs"] == [PR + "7"] and counts["total"]["pending"] == 0


def test_log_learning_append_updates_the_state_file(tmp_path):
    write_log(tmp_path, [row("a", "applied")])
    lc.load(tmp_path)
    entry = {"type": "self", "reported_by": "debug", "improves": "debug", "improves_type": "skill",
             "cause": "general_best_practice", "cause_label": None, "problem": "Did X wrong.",
             "why_missed": "Not in SKILL.md.", "lesson": "Always do Y.", "fix": None, "confidence": "confirmed", "correction_kind": "unsorted",
             "evidence": [{"source": "artifact", "ref": "docs/seeds/a.json", "quote": "q"}]}
    proc = subprocess.run([sys.executable, str(LOG)], input=json.dumps(entry), capture_output=True, text=True,
                          env=_log_env(tmp_path))
    assert proc.returncode == 0, proc.stderr
    stored = json.loads((tmp_path / lc.STATE_NAME).read_text())
    assert lc.fingerprint(tmp_path / "unified-learnings.jsonl") == stored["log"]
    counts = lc.load(tmp_path)
    assert counts["total"]["applied"] == 1 and counts["total"]["pending"] == 1
    assert counts == lc.rebuild_counts(tmp_path)


def test_log_learning_into_an_empty_dir_creates_the_state_file(tmp_path):
    entry = {"type": "self", "reported_by": "debug", "improves": "debug", "improves_type": "skill",
             "cause": "general_best_practice", "cause_label": None, "problem": "Did X wrong.",
             "why_missed": "Not in SKILL.md.", "lesson": "Always do Y.", "fix": None, "confidence": "confirmed", "correction_kind": "unsorted",
             "evidence": [{"source": "artifact", "ref": "docs/seeds/a.json", "quote": "q"}]}
    out = tmp_path / "fresh"
    proc = subprocess.run([sys.executable, str(LOG)], input=json.dumps(entry), capture_output=True, text=True,
                          env=_log_env(out))
    assert proc.returncode == 0, proc.stderr
    assert lc.load(out) == lc.rebuild_counts(out) and lc.load(out)["total"]["pending"] == 1


def _assert_stale_state_left_alone(tmp_path, proc, primed):
    assert proc.returncode == 0, proc.stderr
    state = tmp_path / lc.STATE_NAME
    assert state.read_bytes() == primed   # no delta applied, no re-stamp
    assert json.loads(state.read_text())["log"] != lc.fingerprint(tmp_path / lc.LOG_NAME)
    counts = lc.load(tmp_path)                                             # rebuilt from the log, not from stale counts
    assert counts == lc.rebuild_counts(tmp_path)
    assert json.loads(state.read_text())["log"] == lc.fingerprint(tmp_path / lc.LOG_NAME)
    return counts


def test_update_learning_on_a_stale_state_file_does_not_re_stamp_it(tmp_path):
    write_log(tmp_path, [FULL_ROW])
    lc.load(tmp_path)
    state = tmp_path / lc.STATE_NAME
    primed = state.read_bytes()
    with open(tmp_path / lc.LOG_NAME, "a", encoding="utf-8") as fh:         # the log changed behind the state file's back
        fh.write(json.dumps(row("extra", "applied")) + "\n")
    proc = subprocess.run([sys.executable, str(UPDATE), "--id", ROW_ID, "--status", "rejected", "--reason", "no",
                           "--pr-url", PR + "7"], capture_output=True, text=True, env=_env(tmp_path))
    counts = _assert_stale_state_left_alone(tmp_path, proc, primed)
    assert counts["total"]["applied"] == 1 and counts["total"]["pending"] == 0
    assert counts["rejected_prs"] == [PR + "7"]


def test_log_learning_on_a_stale_state_file_does_not_re_stamp_it(tmp_path):
    write_log(tmp_path, [row("a", "applied")])
    lc.load(tmp_path)
    state = tmp_path / lc.STATE_NAME
    primed = state.read_bytes()
    with open(tmp_path / lc.LOG_NAME, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row("extra", "stale")) + "\n")
    entry = {"type": "self", "reported_by": "debug", "improves": "debug", "improves_type": "skill",
             "cause": "general_best_practice", "cause_label": None, "problem": "Did X wrong.",
             "why_missed": "Not in SKILL.md.", "lesson": "Always do Y.", "fix": None, "confidence": "confirmed", "correction_kind": "unsorted",
             "evidence": [{"source": "artifact", "ref": "docs/seeds/a.json", "quote": "q"}]}
    proc = subprocess.run([sys.executable, str(LOG)], input=json.dumps(entry), capture_output=True, text=True,
                          env=_log_env(tmp_path))
    counts = _assert_stale_state_left_alone(tmp_path, proc, primed)
    assert counts["total"] == {"applied": 1, "pending": 1, "stale": 1, "needs_review": 0}


def test_state_file_is_gitignored():
    ignore = (SCRIPTS.parents[1] / ".gitignore").read_text()
    assert f"claude-code-shared/learnings/{lc.STATE_NAME}" in ignore


def test_recurred_counts_attribution_tag_not_top_level_field():
    counts = lc.count_rows([
        row("1", "applied", attribution_tag={"kind": "recurrence_of", "ref": "x"}),
        row("2", "applied", attribution_tag={"kind": "regression_of", "ref": "x"}),
        row("3", "applied", recurrence_of="x"),
    ])
    assert counts["line"]["recurred"] == 1
