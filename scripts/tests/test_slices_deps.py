"""Tests for scripts/slices/deps.py: first wave, longest chain, chain warning, cycle and unknown-id checks."""

import json
import pathlib
import subprocess
import sys

SHARED = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = SHARED / "scripts" / "slices" / "deps.py"


def _run(slices, *, as_file=None):
    payload = json.dumps(slices)
    if as_file is not None:
        as_file.write_text(payload)
        return subprocess.run([sys.executable, str(SCRIPT), str(as_file)], capture_output=True, text=True)
    return subprocess.run([sys.executable, str(SCRIPT)], input=payload, capture_output=True, text=True)


def test_wide_shape_one_base_three_independent_tops():
    out = _run([
        {"id": "base", "depends_on": []},
        {"id": "a", "depends_on": ["base"]},
        {"id": "b", "depends_on": ["base"]},
        {"id": "c", "depends_on": ["base"]},
    ])
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout)
    assert result["first_wave"] == ["base"]
    assert result["waves"] == [["base"], ["a", "b", "c"]]
    assert len(result["longest_chain"]) == 2
    assert result["longest_chain"][0] == "base"
    assert result["chain_warning"] is False


def test_chain_of_four_warns():
    out = _run([
        {"id": "s1", "depends_on": []},
        {"id": "s2", "depends_on": ["s1"]},
        {"id": "s3", "depends_on": ["s2"]},
        {"id": "s4", "depends_on": ["s3"]},
    ])
    assert out.returncode == 0, out.stderr
    result = json.loads(out.stdout)
    assert result["longest_chain"] == ["s1", "s2", "s3", "s4"]
    assert result["chain_warning"] is True
    assert result["waves"] == [["s1"], ["s2"], ["s3"], ["s4"]]


def test_chain_of_three_does_not_warn():
    out = _run([
        {"id": "s1", "depends_on": []},
        {"id": "s2", "depends_on": ["s1"]},
        {"id": "s3", "depends_on": ["s2"]},
    ])
    assert json.loads(out.stdout)["chain_warning"] is False


def test_cycle_exits_nonzero_naming_both_ids():
    out = _run([
        {"id": "alpha", "depends_on": ["beta"]},
        {"id": "beta", "depends_on": ["alpha"]},
    ])
    assert out.returncode != 0
    assert "alpha" in out.stderr and "beta" in out.stderr
    assert "cycle" in out.stderr


def test_unknown_id_exits_nonzero_naming_it():
    out = _run([{"id": "a", "depends_on": ["ghost"]}])
    assert out.returncode != 0
    assert "ghost" in out.stderr


def test_reads_file_argument_and_slices_object(tmp_path):
    out = _run({"slices": [{"id": "x"}, {"id": "y", "depends_on": ["x"]}]}, as_file=tmp_path / "plan.json")
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["first_wave"] == ["x"]


def test_duplicate_id_exits_2_naming_it():
    out = _run([{"id": "dup"}, {"id": "dup"}])
    assert out.returncode == 2
    assert "dup" in out.stderr


def test_non_list_input_exits_2():
    assert _run("nope").returncode == 2


def test_slice_without_string_id_exits_2():
    assert _run([{"id": 3}]).returncode == 2


def test_independent_slices_all_in_first_wave():
    out = _run([{"id": "a", "depends_on": []}, {"id": "b", "depends_on": []}])
    result = json.loads(out.stdout)
    assert result["first_wave"] == ["a", "b"]
    assert result["waves"] == [["a", "b"]]
    assert len(result["longest_chain"]) == 1
