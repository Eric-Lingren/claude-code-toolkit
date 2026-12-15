"""Characterization tests for the lane config helpers and the lane_select decoupling.

The tests in the first section pin what the
kept modules (lane_writeback, lane_close_no_penalty, drop_audit) and the config helpers do today, using
seams that do not move: the LOG_LEARNING_DEST fallback is observed through the arguments the modules hand on, never
through the module that supplies the default.
"""
import importlib.util
import json
import re
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
LANE = HERE.parent / "learnings-lane"
REAL_LEARNINGS = HERE.parent.parent / "learnings"


def load(name, file=None):
    spec = importlib.util.spec_from_file_location(name + "_cfgtrim_under_test", LANE / f"{file or name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


config = load("config")
wb = load("lane_writeback")
cnp = load("lane_close_no_penalty")
da = load("drop_audit")


# --- lane_writeback ------------------------------------------------------------------------------------------------

def test_writeback_rows_by_id_keys_rows_with_an_id_and_skips_blank_bad_and_idless_lines(tmp_path):
    (tmp_path / "unified-learnings.jsonl").write_text('{"id": "a", "n": 1}\n\nnot json\n{"n": 2}\n{"id": "b"}\n')
    assert wb._rows_by_id(tmp_path) == {"a": {"id": "a", "n": 1}, "b": {"id": "b"}}


def test_writeback_rows_by_id_is_empty_when_the_file_is_missing(tmp_path):
    assert wb._rows_by_id(tmp_path) == {}


def test_writeback_falls_back_to_the_log_learning_dest_env_dir(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    monkeypatch.setattr(wb, "_rows_by_id", lambda learnings_dir: seen.append(Path(learnings_dir)) or {})
    wb.writeback(records=lambda: [])
    assert seen and set(seen) == {tmp_path}


def test_writeback_without_env_or_arg_reads_the_repo_learnings_dir(monkeypatch):
    seen = []
    monkeypatch.delenv("LOG_LEARNING_DEST", raising=False)
    monkeypatch.setattr(wb, "_rows_by_id", lambda learnings_dir: seen.append(Path(learnings_dir)) or {})
    wb.writeback(records=lambda: [])
    assert seen and set(seen) == {REAL_LEARNINGS}


def test_writeback_explicit_learnings_dir_beats_the_env(tmp_path, monkeypatch):
    seen = []
    other = tmp_path / "other"
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    monkeypatch.setattr(wb, "_rows_by_id", lambda learnings_dir: seen.append(Path(learnings_dir)) or {})
    wb.writeback(records=lambda: [], learnings_dir=other)
    assert seen and set(seen) == {other}


# --- lane_close_no_penalty -----------------------------------------------------------------------------------------

def test_close_no_penalty_falls_back_to_the_log_learning_dest_env_dir(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    monkeypatch.setattr(cnp.wb, "_rows_by_id", lambda learnings_dir: seen.append(Path(learnings_dir)) or {})
    res = cnp.close_no_penalty(7, "t", pr_state=lambda: [{"number": 7, "state": "CLOSED"}])
    assert seen == [tmp_path]
    assert res["errors"] == ["target 't' not found: no learning names it"]


def test_close_no_penalty_without_env_or_arg_reads_the_repo_learnings_dir(monkeypatch):
    seen = []
    monkeypatch.delenv("LOG_LEARNING_DEST", raising=False)
    monkeypatch.setattr(cnp.wb, "_rows_by_id", lambda learnings_dir: seen.append(Path(learnings_dir)) or {})
    cnp.close_no_penalty(7, "t", pr_state=lambda: [{"number": 7, "state": "CLOSED"}])
    assert seen == [REAL_LEARNINGS]


def test_close_no_penalty_explicit_dir_beats_the_env(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setenv("LOG_LEARNING_DEST", str(tmp_path))
    monkeypatch.setattr(cnp.wb, "_rows_by_id", lambda learnings_dir: seen.append(Path(learnings_dir)) or {})
    cnp.close_no_penalty(7, "t", learnings_dir=tmp_path / "x", pr_state=lambda: [{"number": 7, "state": "CLOSED"}])
    assert seen == [tmp_path / "x"]


# --- drop_audit ----------------------------------------------------------------------------------------------------

def test_drop_audit_load_rows_keeps_only_object_rows_and_skips_blank_and_bad_lines(tmp_path):
    jsonl_path = tmp_path / "r.jsonl"
    jsonl_path.write_text('{"id": "a", "status": "stale"}\n\nnot json\n[1]\n"s"\n{"id": "b"}\n')
    assert da.load_rows(jsonl_path) == [{"id": "a", "status": "stale"}, {"id": "b"}]


def test_drop_audit_load_rows_raises_on_a_missing_file(tmp_path):
    with pytest.raises(OSError):
        da.load_rows(tmp_path / "missing.jsonl")


def test_drop_audit_runs_on_the_learnings_file_alone_without_reconcile(tmp_path):
    """drop_audit has no dependency on reconcile.py: it audits the stale/invalid rows the interactive flow writes,
    so it audits those rows without reconcile.py."""
    src = (LANE / "drop_audit.py").read_text()
    assert "reconcile" not in src
    rows = [{"id": "a", "status": "stale", "reason": "already_applied"}, {"id": "b", "status": "captured"}]
    assert [row["id"] for row in da.dropped(rows)] == ["a"]


# --- config helpers ------------------------------------------------------------------------------------------------

def test_config_state_dir_env_precedence(monkeypatch):
    monkeypatch.delenv("LANE_STATE_DIR", raising=False)
    monkeypatch.delenv("LEARNINGS_LANE_HOME", raising=False)
    assert config.state_dir() == str(Path(config.DEFAULT_STATE_DIR).expanduser())
    monkeypatch.setenv("LEARNINGS_LANE_HOME", "/h")
    assert config.state_dir() == "/h"
    monkeypatch.setenv("LANE_STATE_DIR", "/s")
    assert config.state_dir() == "/s"


def test_config_show_prints_one_value_as_json_and_rejects_unknown_keys(capsys):
    assert config.main(["show", "LANE_LABEL"]) == 0
    assert json.loads(capsys.readouterr().out) == config.LANE_LABEL
    assert config.main(["show", "NOT_A_KEY"]) == 1


def test_config_show_whole_block_is_json_and_lists_unified_as_a_string(capsys):
    assert config.main(["show"]) == 0
    block = json.loads(capsys.readouterr().out)
    assert block["LANE_LABEL"] == config.LANE_LABEL
    assert block["UNIFIED"] == str(config.UNIFIED)
    assert config.main(["show", "UNIFIED"]) == 0
    assert json.loads(capsys.readouterr().out) == str(config.UNIFIED)


def test_config_state_dir_cli_prints_the_dir(capsys, monkeypatch):
    monkeypatch.setenv("LANE_STATE_DIR", "/s")
    assert config.main(["state-dir"]) == 0
    assert capsys.readouterr().out.strip() == "/s"


def test_config_helpers_the_kept_modules_use_exist():
    for name in ("read_json", "read_jsonl", "log_event", "lane_target", "state_dir", "write_private_atomic",
                 "open_private_append", "trim_jsonl", "git_run", "oneline", "safe_error"):
        assert callable(getattr(config, name)), name
    assert not hasattr(config, "MAX_FAILED_RUNS")  # no failed-run counter exists


def test_config_write_private_atomic_makes_a_0600_file(tmp_path):
    written_path = config.write_private_atomic(tmp_path / "d" / "f.json", "{}")
    assert written_path.read_text() == "{}" and (written_path.stat().st_mode & 0o777) == 0o600


def test_config_log_event_appends_a_json_line_with_ts(tmp_path):
    config.log_event(tmp_path / "e" / "ev.jsonl", {"event": "x"})
    row = json.loads((tmp_path / "e" / "ev.jsonl").read_text())
    assert row["event"] == "x" and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", row["ts"])


# --- decoupling: kept modules do not name other lane modules -------------------------------------------------------

KEPT_CALLERS = ("lane_writeback.py", "lane_close_no_penalty.py")


@pytest.mark.parametrize("name", KEPT_CALLERS)
def test_no_kept_caller_references_lane_select(name):
    src = (LANE / name).read_text()
    assert "lane_select" not in src, f"{name} still references lane_select"
    assert "load_rows" not in src, f"{name} still calls load_rows"


REMOVED_NAMES = ("lane_attempts", "verify_comment_quotes", "requirement_ledger", "require_ledger", "LedgerError")


@pytest.mark.parametrize("name", ("lane_writeback.py", "lane_close_no_penalty.py"))
def test_writeback_and_close_no_penalty_name_no_removed_module(name):
    src = (LANE / name).read_text()
    for removed in REMOVED_NAMES:
        assert removed not in src, f"{name} still names {removed}"


def test_config_unified_is_the_learnings_file_the_lane_always_read():
    assert config.UNIFIED == REAL_LEARNINGS / "unified-learnings.jsonl"
    assert config.UNIFIED.parent == REAL_LEARNINGS


def test_close_no_penalty_loads_config():
    assert cnp.config.UNIFIED == config.UNIFIED
    assert cnp.config.read_jsonl is not None


DELETED_SECTION_NAMES = (
    "TARGET_TIMEOUT_MINUTES", "MAX_CONCURRENT_TARGETS", "BOOT_TIMEOUT_SECONDS", "BOOT_CHECK_MODEL",
    "TARGET_ERROR_TAIL_CHARS", "LOCK_FILE_NAME", "PGROUP_REGISTRY_DIR", "SKIP_STREAK_FILE", "SKIP_STREAK_NOTIFY_AT",
    "NOTIFY_BODY_MAX_CHARS", "EVENTS_MAX_BYTES", "EVENTS_KEEP_BYTES", "INVARIANT_SNAPSHOT_FILE", "SAFETY_ALLOWED_DIRTY",
    "GROUP_THRESHOLD", "CROSS_TARGET_MIN", "GH_LIST_LIMIT_ISSUES", "MAX_LANE_FILES", "NOTIFY_DEDUP_FILE",
    "NOTIFIED_MAX_TOKENS", "NOTIFY_TIMEOUT_SECONDS", "CAPTURE_DEDUP_FILE", "CAPTURE_DEDUP_MAX_TOKENS",
    "CAPTURE_DEDUP_TTL_SECONDS", "IDEA_TIMEOUT_SECONDS", "IDEA_TITLE_MAX_CHARS", "LAUNCHD_LABEL",
    "TICK_INTERVAL_MINUTES", "CLAUDE_CONFIG_DIR", "LANE_REPO", "NODE_BIN_DIR", "LAUNCHD_OUT_LOG", "LAUNCHD_ERR_LOG")
KEPT_MODULES = ("lane_writeback", "lane_close_no_penalty", "lane_benchmark", "tick_record", "lane_status", "lane_cost",
                "exit_bar", "drop_audit", "requirement_split", "requirement_verdicts", "requirement_drafter",
                "interactive_run", "procgroup", "lane_loader", "ledger_checks", "learnings_push")


def test_config_has_no_section_for_modules_outside_the_kept_set():
    assert "read only by modules that PR 2" not in (LANE / "config.py").read_text()
    block = config.block()
    assert not [section_name for section_name in DELETED_SECTION_NAMES if section_name in block]
    assert "UNIFIED" in block and "CLAUDE_BIN" in block and "PUSH_ALLOWLIST" in block


def test_every_config_constant_a_kept_module_reads_still_exists():
    import ast
    for mod in KEPT_MODULES:
        src = LANE / f"{mod}.py"
        if mod == "learnings_push":  # moved out of the lane dir; still reads lane config constants
            src = HERE.parent / "learning" / "learnings-push.py"
        tree = ast.parse(src.read_text())
        read = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id in ("config", "cfg")}
        missing = {attr_name for attr_name in read if not hasattr(config, attr_name)}
        assert not missing, f"{mod} reads {sorted(missing)}, which config does not define"
