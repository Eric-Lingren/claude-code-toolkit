"""Tests for packet_status.py, the review-state lookup gxpush calls."""
import json
import os
import pathlib
import subprocess
import sys

SHARED = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = SHARED / "scripts" / "pr-revise-watcher" / "packet_status.py"
SCHEMA = SHARED / "contracts" / "pr-revise-packet-schema.json"


def run(home, *args):
    env = dict(os.environ, PR_REVISE_WATCHER_HOME=str(home))
    return subprocess.run([sys.executable, str(SCRIPT), "status", *args],
                          capture_output=True, text=True, env=env)


def write_index(home, entries):
    (home / "packet-index.json").write_text(json.dumps({"entries": entries}))


def e(state, rnd=1, pr=7, branch="feat/x", repo="o/r"):
    return {"repo": repo, "pr": pr, "branch": branch, "round": rnd, "review_state": state}


def test_no_index_is_none(tmp_path):
    r = run(tmp_path, "--repo", "o/r", "--branch", "feat/x")
    assert r.returncode == 0 and r.stdout.strip() == "none"


def test_each_state_by_branch(tmp_path):
    for st in ("unreviewed", "reviewed", "dead"):
        write_index(tmp_path, [e(st)])
        r = run(tmp_path, "--repo", "o/r", "--branch", "feat/x")
        assert r.returncode == 0 and r.stdout.strip() == st


def test_lookup_by_pr(tmp_path):
    write_index(tmp_path, [e("unreviewed")])
    assert run(tmp_path, "--repo", "o/r", "--pr", "7").stdout.strip() == "unreviewed"


def test_other_branch_or_repo_is_none(tmp_path):
    write_index(tmp_path, [e("unreviewed")])
    assert run(tmp_path, "--repo", "o/r", "--branch", "other").stdout.strip() == "none"
    assert run(tmp_path, "--repo", "o/z", "--branch", "feat/x").stdout.strip() == "none"


def test_latest_round_wins(tmp_path):
    write_index(tmp_path, [e("unreviewed", 1), e("reviewed", 2)])
    assert run(tmp_path, "--repo", "o/r", "--branch", "feat/x").stdout.strip() == "reviewed"


def test_missing_review_state_defaults_unreviewed(tmp_path):
    ent = e("x")
    del ent["review_state"]
    write_index(tmp_path, [ent])
    assert run(tmp_path, "--repo", "o/r", "--branch", "feat/x").stdout.strip() == "unreviewed"


def test_corrupt_index_errors(tmp_path):
    (tmp_path / "packet-index.json").write_text("{not json")
    r = run(tmp_path, "--repo", "o/r", "--branch", "feat/x")
    assert r.returncode != 0


def test_schema_has_optional_review_state():
    s = json.loads(SCHEMA.read_text())
    assert s["properties"]["review_state"]["enum"] == ["unreviewed", "reviewed", "dead"]
    assert "review_state" not in s["required"]


# --- worker refusal ------------------------------------------------------------------------------

WATCHER_DIR = SHARED / "scripts" / "pr-revise-watcher"
SET_REPLY = SHARED / "scripts" / "egress" / "set-reply-status.py"
REVIEW_SESSION = WATCHER_DIR / "review_session.py"


def _worker_env(home):
    return dict(os.environ, PR_REVISE_WATCHER_HOME=str(home), PR_REVISE_WORKER="1")


def test_review_session_refuses_in_worker(tmp_path):
    r = subprocess.run([sys.executable, str(REVIEW_SESSION), "--repo", "o/r", "--pr", "7", "confirm"],
                       capture_output=True, text=True, env=_worker_env(tmp_path))
    assert r.returncode == 1 and "refused" in r.stderr


def test_set_reply_status_refuses_in_worker_and_leaves_file(tmp_path):
    f = tmp_path / "t.json"
    doc = json.dumps({"tasks": [{"id": "T-1", "task_type": "reply", "status": "not_started"}]})
    f.write_text(doc)
    r = subprocess.run([sys.executable, str(SET_REPLY), str(f), "T-1", "posted"],
                       capture_output=True, text=True, env=_worker_env(tmp_path))
    assert r.returncode == 1 and "refused" in r.stderr and f.read_text() == doc
    ok = subprocess.run([sys.executable, str(SET_REPLY), str(f), "T-1", "posted"],
                        capture_output=True, text=True,
                        env={k: v for k, v in _worker_env(tmp_path).items() if k != "PR_REVISE_WORKER"})
    assert ok.returncode == 0


def test_packet_status_writers_refuse_in_worker_but_status_and_register_work(tmp_path):
    code = ("import sys; sys.path.insert(0, %r); import packet_status as p\n"
            "p.register('o/r', 7, 'b', 1); print(p.lookup('o/r', pr=7))\n"
            "for f in (lambda: p.mark_reviewed('o/r', 7), lambda: p.mark_dead('o/r', 7)):\n"
            "    try: f()\n"
            "    except SystemExit as e: print('exit', e.code)\n") % str(WATCHER_DIR)
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=_worker_env(tmp_path))
    assert r.stdout.split() == ["unreviewed", "exit", "1", "exit", "1"], (r.stdout, r.stderr)
    assert "refused" in r.stderr
    assert run(tmp_path, "--repo", "o/r", "--pr", "7").stdout.strip() == "unreviewed"
