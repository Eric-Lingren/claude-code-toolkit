import importlib.util
from pathlib import Path

LANE = Path(__file__).resolve().parents[1] / "learnings-lane"
spec = importlib.util.spec_from_file_location("lane_config_helpers_under_test", LANE / "config.py")
config = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config)


def test_lane_target_strips_prefix_only_when_present():
    assert config.lane_target(config.LANE_BRANCH_PREFIX + "tdd") == "tdd"
    assert config.lane_target("feat/x") == "feat/x"


def test_read_json_returns_none_for_missing_or_bad(tmp_path):
    assert config.read_json(tmp_path / "nope.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    assert config.read_json(bad) is None
    ok = tmp_path / "ok.json"
    ok.write_text('{"a": 1}')
    assert config.read_json(ok) == {"a": 1}


def test_read_jsonl_skips_blank_and_bad_and_optionally_non_dicts(tmp_path):
    f = tmp_path / "r.jsonl"
    f.write_text('{"a": 1}\n\nnot json\n[1]\n')
    assert config.read_jsonl(f) == [{"a": 1}, [1]]
    assert config.read_jsonl(f, dicts_only=True) == [{"a": 1}]


def test_safe_error_redacts_and_caps():
    assert "ghp_abc123" not in config.safe_error("boom ghp_abc123")
    assert len(config.safe_error("x" * 5000)) == config.EVENT_ERROR_MAX_CHARS
