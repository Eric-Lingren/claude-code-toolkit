"""slices contract: slices-schema.json is validated by validate-schema.sh."""
import copy
import json
import subprocess
import sys
from pathlib import Path

SHARED = Path(__file__).resolve().parent.parent.parent
SCHEMA = SHARED / "contracts" / "slices-schema.json"
VALIDATE = SHARED / "scripts" / "shared" / "validate-schema.sh"

sys.path.insert(0, str(SHARED / "scripts" / "slices"))
import gate  # noqa: E402


def _split_fixture():
    return copy.deepcopy(json.loads(SCHEMA.read_text())["examples"][1])


def _run_instance(tmp_path, data):
    f = tmp_path / "slices.json"
    f.write_text(json.dumps(data))
    return subprocess.run(
        ["bash", str(VALIDATE), "--instance", str(SCHEMA), str(f)],
        capture_output=True, text=True,
    )


def test_examples_cover_one_pr_and_split_with_blue_floor():
    examples = json.loads(SCHEMA.read_text())["examples"]
    assert [e["verdict"] for e in examples] == ["one_pr", "split"]
    assert len(examples[0]["slices"]) == 1
    split = examples[1]["slices"]
    assert len(split) == 3
    assert any(s["band"] == "blue" and s["floor"] for s in split)


def test_no_args_run_reports_slices_examples_valid():
    r = subprocess.run(["bash", str(VALIDATE)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "slices-schema.json" in r.stdout and "example(s) valid" in r.stdout


def test_valid_split_fixture_passes(tmp_path):
    r = _run_instance(tmp_path, _split_fixture())
    assert r.returncode == 0, r.stdout + r.stderr


def test_missing_source_seed_fails(tmp_path):
    data = _split_fixture()
    del data["source_seed"]
    assert _run_instance(tmp_path, data).returncode != 0


def test_band_purple_fails(tmp_path):
    data = _split_fixture()
    data["slices"][0]["band"] = "purple"
    assert _run_instance(tmp_path, data).returncode != 0


def test_schema_version_2_fails(tmp_path):
    data = _split_fixture()
    data["schema_version"] = "2"
    assert _run_instance(tmp_path, data).returncode != 0


def test_example_bands_agree_with_the_gate():
    for example in json.loads(SCHEMA.read_text())["examples"]:
        for item in example["slices"]:
            active = [f for f in item["flags"] if not f["waived"]]
            band, _ = gate.band_for(item["score"]["complexity"], item["est_code_lines"],
                                    active, item["floor"])
            assert band == item["band"], item["id"]
