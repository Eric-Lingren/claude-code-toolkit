"""slice-scorer contract: schema validation, agent frontmatter and tier entry."""
import copy
import json
import re
import subprocess
from pathlib import Path

SHARED = Path(__file__).resolve().parent.parent.parent
SCHEMA = SHARED / "contracts" / "slice-score-schema.json"
VALIDATE = SHARED / "scripts" / "shared" / "validate-schema.sh"
AGENT = SHARED / "agents" / "slice-scorer.md"
TIERS = SHARED / "resources" / "model-tiers.json"


def _run_instance(tmp_path, data):
    f = tmp_path / "score.json"
    f.write_text(json.dumps(data))
    return subprocess.run(
        ["bash", str(VALIDATE), "--instance", str(SCHEMA), str(f)],
        capture_output=True, text=True,
    )


def _example():
    return copy.deepcopy(json.loads(SCHEMA.read_text())["examples"][0])


def test_no_args_run_reports_score_examples_valid():
    r = subprocess.run(["bash", str(VALIDATE)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "slice-score-schema.json" in r.stdout


def test_valid_example_passes(tmp_path):
    assert _run_instance(tmp_path, _example()).returncode == 0


def test_complexity_11_fails(tmp_path):
    d = _example()
    d["complexity"] = 11
    assert _run_instance(tmp_path, d).returncode != 0


def test_complexity_zero_fails(tmp_path):
    d = _example()
    d["complexity"] = 0
    assert _run_instance(tmp_path, d).returncode != 0


def test_extra_field_fails(tmp_path):
    d = _example()
    d["extra"] = "x"
    assert _run_instance(tmp_path, d).returncode != 0


def test_agent_frontmatter_grants_no_tools():
    fm = AGENT.read_text().split("---")[1]
    assert re.search(r"^name: slice-scorer$", fm, re.M)
    # An empty `tools: []` list grants every tool. Deny the one listed tool instead.
    assert re.search(r"^tools: Read$", fm, re.M)
    assert re.search(r"^disallowedTools: Read$", fm, re.M)


def test_model_tiers_has_slice_scorer_entry():
    assert "slice-scorer" in json.loads(TIERS.read_text())["agents"]
