"""Every learnings-lane model call is pinned to Opus through a named config constant.

A later downgrade of one lane step must be a one-constant change in config.py, so no call site may carry a
hard-coded model string or rely on the claude CLI default.
"""
import ast
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SHARED = Path(__file__).resolve().parent.parent.parent
LANE = SHARED / "scripts" / "learnings-lane"
sys.path.insert(0, str(LANE))


def load(name):
    spec = importlib.util.spec_from_file_location(name, LANE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


config = load("config")
hr = load("validator_stage")

# One constant per lane step.
STEP_CONSTANTS = [
    "SPLITTER_MODEL", "SPLIT_CHECKER_MODEL", "MISTAKE_GROUPER_MODEL", "MISTAKE_CHECKER_MODEL", "VALIDATOR_MODEL", "DRAFTER_MODEL", "BENCHMARK_MODEL",
    "TEST_CASE_MODEL", "OWNER_PROPOSER_MODEL", "OWNER_JUDGE_MODEL", "BENCHMARK_JUDGE_MODEL", "ASSERTION_DRAFT_MODEL", "CALIBRATION_MODEL",
    "FIX_COMMIT_MATCHER_MODEL", "CORRECTION_KIND_MODEL",
]
# Steps whose default is not Opus (config edits tuned from pilot numbers).
NON_OPUS = {"MISTAKE_GROUPER_MODEL": "sonnet", "MISTAKE_CHECKER_MODEL": "sonnet", "TEST_CASE_MODEL": "sonnet",
            "ASSERTION_DRAFT_MODEL": "sonnet", "BENCHMARK_JUDGE_MODEL": "haiku", "FIX_COMMIT_MATCHER_MODEL": "haiku",
            "CORRECTION_KIND_MODEL": "haiku"}


def lane_modules():
    return sorted(path for path in LANE.glob("*.py"))


def tree_of(path):
    return ast.parse(path.read_text(), filename=str(path))


def opus_id():
    """The Opus model id the repo already uses: the T4 tier in resources/model-tiers.json."""
    tiers = json.loads((SHARED / "resources" / "model-tiers.json").read_text())["tiers"]
    return tiers["T4"]["model"]


def is_config_model(node):
    """config.<NAME>_MODEL attribute access."""
    return (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "config"
            and node.attr.endswith("_MODEL"))


def claude_command_lists(tree):
    """List literals that build a `claude -p ...` command line."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.List):
            continue
        consts = [elt.value for elt in node.elts if isinstance(elt, ast.Constant)]
        if "-p" in consts and "claude" in ast.unparse(node).lower():
            yield node


def model_flag_value(lst):
    for index, element in enumerate(lst.elts[:-1]):
        if isinstance(element, ast.Constant) and element.value == "--model":
            return lst.elts[index + 1]
    return None


# --- constants --------------------------------------------------------------

def test_opus_id_is_the_repo_tier_id():
    assert config.OPUS_MODEL == opus_id() == "opus"


@pytest.mark.parametrize("name", STEP_CONSTANTS)
def test_each_step_constant_resolves_to_its_default(name):
    assert getattr(config, name) == NON_OPUS.get(name, opus_id())


def test_every_model_constant_in_config_is_opus_and_listed():
    found = {setting for setting in config.block() if setting.endswith("_MODEL")}
    assert found - {"OPUS_MODEL", "SONNET_MODEL", "HAIKU_MODEL"} == set(STEP_CONSTANTS)
    assert all(config.block()[setting] == NON_OPUS.get(setting, opus_id()) for setting in found - {"SONNET_MODEL", "HAIKU_MODEL"})


# --- call sites (AST) -------------------------------------------------------

def test_call_claude_calls_pass_an_explicit_config_model():
    sites = 0
    for path in lane_modules():
        for node in ast.walk(tree_of(path)):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", None)) == "call_claude":
                sites += 1
                model = node.args[1] if len(node.args) > 1 else next(
                    (keyword.value for keyword in node.keywords if keyword.arg == "model"), None)
                assert model is not None and is_config_model(model), (
                    f"{path.name}:{node.lineno} call_claude without an explicit config.*_MODEL")
    assert sites >= 2  # validate + draft


def test_call_claude_model_parameter_has_no_default():
    fn = next(node for node in ast.walk(tree_of(LANE / "validator_stage.py"))
              if isinstance(node, ast.FunctionDef) and node.name == "call_claude")
    params = [param.arg for param in fn.args.args]
    assert params[1] == "model"
    assert len(params) - len(fn.args.defaults) >= 2, "model must not have a default"


def test_every_claude_p_command_pins_a_model():
    sites = []
    for path in lane_modules():
        if path.name in ("bench_runner.py", "skill_estimate.py"):  # model arrives in extra_args (callers pin it, test_case_runner.py) / is the probed one
            continue
        for lst in claude_command_lists(tree_of(path)):
            sites.append((path.name, lst.lineno))
            val = model_flag_value(lst)
            assert val is not None, f"{path.name}:{lst.lineno} claude -p command without --model"
            ok = is_config_model(val) or (isinstance(val, ast.Name) and val.id == "model")
            assert ok, f"{path.name}:{lst.lineno} --model is not a config.*_MODEL constant"
    names = {site[0] for site in sites}
    assert {"validator_stage.py"} <= names  # lane_benchmark passes --model via bench_runner extra_args, not a claude -p list


def test_no_hard_coded_haiku_string_in_lane_code():
    for path in lane_modules():
        if path.name in ("config.py", "skill_estimate.py"):  # config defines the id; skill_estimate only classifies model names
            continue
        for node in ast.walk(tree_of(path)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value.strip().lower() != "haiku", f"{path.name}:{node.lineno} hard-coded 'haiku'"


def test_config_comment_no_longer_says_haiku_drafts():
    text = (LANE / "config.py").read_text()
    assert "Haiku drafts" not in text and "haiku drafts" not in text


# --- behaviour: the commands that actually run --------------------------------

class _P:
    returncode = 0
    stdout = "{}"
    stderr = ""


def _model_of(cmd):
    return cmd[cmd.index("--model") + 1]


def test_call_claude_runs_with_the_given_model(monkeypatch):
    seen = {}

    def fake(cmd, **kw):
        seen["cmd"] = cmd
        return _P()
    monkeypatch.setattr(hr.procgroup, "run_killpg", fake)
    hr.call_claude("hi", config.DRAFTER_MODEL)
    assert _model_of(seen["cmd"]) == "opus"


def test_validate_and_draft_use_their_own_constants(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(hr, "call_claude", lambda prompt, model=None, stdin=None: calls.append(model) or
                        json.dumps({"id": "r1", "verdict": "valid", "file_path": str(tmp_path / "f.md")}))
    row = {"id": "r1", "improves": "x", "improves_type": "skill"}
    hr.validate(row)
    (tmp_path / "f.md").write_text("body")
    hr.draft(row, {"verdict": "valid", "file_path": str(tmp_path / "f.md")})
    assert calls == [config.VALIDATOR_MODEL, config.DRAFTER_MODEL]
