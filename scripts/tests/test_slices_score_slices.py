"""score_slices.py builds the gates and scores files from raw scorer results."""
import json
import subprocess
import sys
from pathlib import Path

SHARED = Path(__file__).resolve().parents[2]
SCRIPT = SHARED / "scripts" / "slices" / "score_slices.py"
THRESHOLDS = SHARED / "resources" / "slices" / "default-thresholds.json"


def result(complexity):
    return {"complexity": complexity, "explanation": "x", "review_flags": []}


def run(tmp_path, ids, results):
    specs = [{"id": i, "files": [{"path": "helm/values.yaml" if i == "S1" else "src/a.py"}],
              "est_code_lines": 10, "floor": False} for i in ids]
    (tmp_path / "specs.json").write_text(json.dumps(specs))
    (tmp_path / "results.json").write_text(json.dumps(results))
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--thresholds", str(THRESHOLDS),
         "--specs", str(tmp_path / "specs.json"), "--results", str(tmp_path / "results.json"),
         "--gates", str(tmp_path / "gates.json"), "--scores", str(tmp_path / "scores.json")],
        capture_output=True, text=True)


def read(tmp_path, name):
    return json.loads((tmp_path / f"{name}.json").read_text())


def test_writes_gates_with_path_flags_and_raw_scores(tmp_path):
    r = run(tmp_path, ["S1", "S2"], {"S1": result(1), "S2": result(1)})
    assert r.returncode == 0, r.stderr
    gates = read(tmp_path, "gates")
    assert [f["name"] for f in gates["S1"]["flags"]] == ["infra"]
    assert gates["S1"]["band"] == "red" and gates["S2"]["band"] == "green"
    assert read(tmp_path, "scores") == {"S1": result(1), "S2": result(1)}


def test_resplit_round_keeps_unchanged_and_drops_removed(tmp_path):
    run(tmp_path, ["S1", "S2"], {"S1": result(1), "S2": result(1)})
    r = run(tmp_path, ["S2", "S3"], {"S3": result(3)})
    assert r.returncode == 0, r.stderr
    assert sorted(read(tmp_path, "gates")) == ["S2", "S3"]
    assert read(tmp_path, "scores")["S2"] == result(1)


def test_slice_without_a_result_writes_nothing(tmp_path):
    r = run(tmp_path, ["S1", "S2"], {"S1": result(1)})
    assert r.returncode == 1 and "S2" in r.stderr
    assert not (tmp_path / "gates.json").exists()
