"""pr-revise banner_actions.main run with the argv each caller really builds.

alerts._send passes --command; alert_kit.banner(SPEC, ..., actionable=True) does not (and may
pass --pr). Nothing real runs: alerter is a fake that prints a canned answer, and the click
command is recorded instead of run.
"""
import json
import stat
import sys
from pathlib import Path

import pytest

SHARED = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SHARED / "scripts" / "pr-revise-watcher"))

import alerts  # noqa: E402  (first: config puts the shared core on sys.path)
import alert_kit  # noqa: E402
import banner_actions  # noqa: E402

FAKE_ALERTER = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_ALERTER_LOG"], "w") as fh:
    json.dump(sys.argv[1:], fh)
print(os.environ["FAKE_ALERTER_ANSWER"])
"""


@pytest.fixture
def rig(tmp_path, monkeypatch):
    alerter = tmp_path / "alerter"
    alerter.write_text(FAKE_ALERTER)
    alerter.chmod(alerter.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PR_REVISE_WATCHER_ALERTER", str(alerter))
    monkeypatch.setenv("FAKE_ALERTER_LOG", str(tmp_path / "alerter.json"))
    monkeypatch.setenv("FAKE_ALERTER_ANSWER", "@CONTENTCLICKED")
    marker = tmp_path / "clicked"
    monkeypatch.setattr(alert_kit, "find_workspace", lambda spec: "workspace:7")
    monkeypatch.setattr(alert_kit, "click_command",
                        lambda spec, ws: f"echo {ws} > {marker}")
    return marker, tmp_path / "alerter.json"


def kit_argv(monkeypatch, **kw):
    """The argv alert_kit.banner hands to banner_actions for an actionable banner."""
    seen = []
    with monkeypatch.context() as m:  # subprocess is shared: undo before main() runs
        m.setattr(alert_kit.subprocess, "Popen", lambda args, **_kw: seen.append(args))
        alert_kit.banner(alerts.SPEC, "T", "M", "workspace:7", actionable=True, **kw)
    assert len(seen) == 1
    assert seen[0][1] == alerts.SPEC.banner_actions
    return seen[0][2:]


def test_alert_kit_actionable_argv_runs_and_click_opens_watcher_workspace(rig, monkeypatch):
    marker, log = rig
    assert banner_actions.main(kit_argv(monkeypatch)) == 0
    call = json.loads(log.read_text())
    assert call[call.index("--title") + 1] == "T"
    assert call[call.index("--message") + 1] == "M"
    assert call[call.index("--group") + 1].startswith("pr-revise-watcher-")
    assert marker.read_text().strip() == "workspace:7"


def test_alert_kit_argv_with_pr_queues_an_open_request(rig, state, monkeypatch):
    marker, _ = rig
    st, _ = state
    assert banner_actions.main(kit_argv(monkeypatch, pr=21348)) == 0
    assert not marker.exists()  # the click no longer runs a cmux command outside cmux
    assert open_request_kit.take(str(st)) == ["21348"]


def test_explicit_command_wins_over_default(rig, tmp_path):
    marker, _ = rig
    mine = tmp_path / "mine"
    argv = ["--title", "T", "--message", "M", "--command", f"echo mine > {mine}"]
    assert banner_actions.main(argv) == 0
    assert mine.read_text().strip() == "mine"
    assert not marker.exists()


@pytest.mark.parametrize("answer", ["@CONTENTCLICKED", "@ACTIONCLICKED", "Open PR"])
def test_click_answers_run_the_command(rig, monkeypatch, answer):
    marker, _ = rig
    monkeypatch.setenv("FAKE_ALERTER_ANSWER", answer)
    assert banner_actions.main(["--title", "T", "--message", "M"]) == 0
    assert marker.exists()


@pytest.mark.parametrize("answer", ["Later", "@CLOSED", "@TIMEOUT"])
def test_later_close_timeout_do_nothing(rig, monkeypatch, answer):
    marker, _ = rig
    monkeypatch.setenv("FAKE_ALERTER_ANSWER", answer)
    assert banner_actions.main(["--title", "T", "--message", "M"]) == 0
    assert not marker.exists()


def test_no_alerter_exits_127(rig, monkeypatch):
    monkeypatch.setenv("PR_REVISE_WATCHER_ALERTER", "")
    assert banner_actions.main(["--title", "T", "--message", "M"]) == 127


# --- click -> open request (the click runs outside cmux; the pane opens the PR) ---

import open_request_kit  # noqa: E402
import config  # noqa: E402


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(banner_actions, "CLICK_LOG", str(tmp_path / "state" / "click-errors.log"))
    forward = tmp_path / "forward"
    monkeypatch.setenv("PR_REVISE_WATCHER_OPEN_APP", f"echo up > {forward}")
    return tmp_path / "state", forward


@pytest.mark.parametrize("answer", ["@CONTENTCLICKED", "@ACTIONCLICKED", "Open PR"])
def test_click_with_pr_queues_request_and_never_runs_the_cmux_command(rig, state, monkeypatch, answer):
    marker, _ = rig
    st, forward = state
    monkeypatch.setenv("FAKE_ALERTER_ANSWER", answer)
    argv = ["--title", "T", "--message", "M", "--command", f"echo cmux > {marker}",
            "--pr", "42", "--repo", "Org/Repo"]
    assert banner_actions.main(argv) == 0
    assert not marker.exists()  # the cmux command would hit the refused socket
    assert open_request_kit.take(str(st)) == ["Org/Repo#42"]
    assert forward.exists()  # cmux brought forward even with no running view


def test_click_with_pr_and_no_repo_queues_bare_number(rig, state):
    st, _ = state
    assert banner_actions.main(["--title", "T", "--message", "M", "--pr", "7"]) == 0
    assert open_request_kit.take(str(st)) == ["7"]


@pytest.mark.parametrize("answer", ["Later", "@CLOSED", "@TIMEOUT"])
def test_later_with_pr_queues_nothing(rig, state, monkeypatch, answer):
    st, forward = state
    monkeypatch.setenv("FAKE_ALERTER_ANSWER", answer)
    assert banner_actions.main(["--title", "T", "--message", "M", "--pr", "7"]) == 0
    assert open_request_kit.take(str(st)) == [] and not forward.exists()


def test_failed_cmux_forward_is_logged_not_swallowed(rig, state, monkeypatch):
    st, _ = state
    monkeypatch.setenv("PR_REVISE_WATCHER_OPEN_APP", "echo socket refused >&2; exit 3")
    assert banner_actions.main(["--title", "T", "--message", "M", "--pr", "7"]) == 0
    log = (st / "click-errors.log").read_text()
    assert "exited 3" in log and "socket refused" in log


def test_failed_plain_click_command_is_logged(rig, state):
    st, _ = state
    assert banner_actions.main(["--title", "T", "--message", "M", "--command", "exit 5"]) == 0
    assert "exited 5" in (st / "click-errors.log").read_text()


def test_notify_once_banner_passes_pr_and_repo_to_banner_actions(tmp_path, monkeypatch):
    launched = []
    monkeypatch.setattr(config, "STATE_DIR", str(tmp_path))
    monkeypatch.setenv("PR_REVISE_WATCHER_ALERTER", "/x/alerter")
    monkeypatch.setattr(alerts.alert_kit.subprocess, "Popen", lambda args, **kw: launched.append(args))
    wt = tmp_path / "wt"
    wt.mkdir()
    assert alerts.notify_once("done", "k", "T", "M", worktree=str(wt), pr=42, repo="Org/Repo")
    args = launched[0]
    assert args[args.index("--pr") + 1] == "42"
    assert args[args.index("--repo") + 1] == "Org/Repo"


def test_each_pr_gets_its_own_banner_group(rig):
    """alerter replaces a banner in the same group, so PRs must not share one."""
    _, log = rig
    groups = []
    for pr in (1, 2):
        banner_actions.main(["--title", "PR revise finished", "--message", "m", "--pr", str(pr)])
        call = json.loads(log.read_text())
        groups.append(call[call.index("--group") + 1])
    assert len(set(groups)) == 2


def test_banners_with_no_pr_are_grouped_by_title(rig):
    _, log = rig
    groups = []
    for title in ("PR #1 ready to merge", "PR #2 ready to merge"):
        banner_actions.main(["--title", title, "--message", "m"])
        call = json.loads(log.read_text())
        groups.append(call[call.index("--group") + 1])
    assert len(set(groups)) == 2
