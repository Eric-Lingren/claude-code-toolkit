"""Relay gaps that block the live /pr-revise hand-off: reply-task status write-back, top-level
reply dedupe and the previously unassigned $combined_draft in post-github."""
import json
import pathlib
import subprocess
import sys

SHARED = pathlib.Path(__file__).resolve().parents[2]
SETTER = SHARED / "scripts" / "egress" / "set-reply-status.py"
POST_GITHUB = SHARED / "agents" / "egress" / "github" / "post-github.md"
RELAY = SHARED / "skills" / "relay" / "SKILL.md"
sys.path.insert(0, str(SHARED / "scripts" / "pr-revise-watcher"))
import packet_status  # noqa: E402


def task(tid, kind="reply", status="not_started"):
    return {"id": tid, "title": "t", "type": "AFK", "description": "d", "acceptance_criteria": ["a"],
            "blocked_by": [], "status": status, "branch": None, "pr": None, "task_type": kind}


def write(tmp_path):
    p = tmp_path / "tasks.json"
    p.write_text(json.dumps({"tasks": [task("T-0001", "code", "done"), task("T-0002"), task("T-0003")]}))
    return p


def run(p, tid, outcome):
    return subprocess.run([sys.executable, str(SETTER), str(p), tid, outcome], capture_output=True, text=True)


def statuses(p):
    return {t["id"]: t["status"] for t in json.loads(p.read_text())["tasks"]}


def test_posted_resolved_and_copy_only_become_done(tmp_path):
    for i, outcome in enumerate(("posted", "resolved", "copy-only")):
        p = write(tmp_path)
        r = run(p, "T-0002", outcome)
        assert r.returncode == 0 and json.loads(r.stdout) == {"task_id": "T-0002", "status": "done"}
        assert statuses(p) == {"T-0001": "done", "T-0002": "done", "T-0003": "not_started"}


def test_failed_is_recorded_and_skipped_leaves_the_task_pending(tmp_path):
    p = write(tmp_path)
    assert run(p, "T-0002", "failed").returncode == 0
    assert statuses(p)["T-0002"] == "failed"
    p = write(tmp_path)
    assert json.loads(run(p, "T-0003", "skipped").stdout)["status"] == "not_started"
    assert statuses(p)["T-0003"] == "not_started"


def test_only_reply_tasks_and_known_ids(tmp_path):
    p = write(tmp_path)
    assert run(p, "T-0001", "posted").returncode == 1
    assert run(p, "T-0099", "posted").returncode == 1
    assert run(p, "T-0002", "bogus").returncode == 2
    assert statuses(p)["T-0001"] == "done"


def test_relay_documents_the_write_back_and_preapproved_files():
    text = RELAY.read_text()
    assert "set-reply-status.py" in text
    assert "Pre-approved task files" in text and "review_session.py" in text


PREPARE = SHARED / "scripts" / "egress" / "github-reply-prepare.sh"


def test_post_github_delegates_body_assembly_and_idempotency_to_the_script():
    text = POST_GITHUB.read_text()
    assert PREPARE.exists() and "github-reply-prepare.sh" in text
    # the agent reads combined_draft from the script output before the POST that uses it
    assert text.index("jq -r '.combined_draft'") < text.index('jq -n --arg body "${combined_draft}"')
    # no inline idempotency query or body assembly left in the agent file
    assert 'combined_draft="${draft}"' not in text


def test_prepare_script_dedupes_top_level_comments():
    text = PREPARE.read_text()
    assert '"$thread_id_type" = "database_id"' in text
    assert "/issues/${pr_number}/comments" in text


def test_mark_reviewed_flips_only_unreviewed_entries_of_that_pr(tmp_path):
    idx = tmp_path / "idx.json"
    ent = lambda pr, rnd, st: {"repo": "o/r", "pr": pr, "branch": "b", "round": rnd, "review_state": st}  # noqa: E731
    idx.write_text(json.dumps({"entries": [ent(7, 1, "unreviewed"), ent(7, 2, "unreviewed"),
                                           ent(7, 3, "dead"), ent(8, 1, "unreviewed")]}))
    assert packet_status.mark_reviewed("o/r", 7, rounds={1}, index_path=str(idx)) == 1
    assert packet_status.mark_reviewed("o/r", 7, index_path=str(idx)) == 1
    states = [(e["pr"], e["round"], e["review_state"]) for e in json.loads(idx.read_text())["entries"]]
    assert states == [(7, 1, "reviewed"), (7, 2, "reviewed"), (7, 3, "dead"), (8, 1, "unreviewed")]
