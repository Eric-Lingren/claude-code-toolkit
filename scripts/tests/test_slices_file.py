import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "slices" / "slices_file.py"


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                          capture_output=True, text=True)


def spec(sid, deps=()):
    return {
        "id": sid, "title": f"Slice {sid}",
        "files": [{"path": f"src/{sid}.py", "kind": "new"}],
        "est_code_lines": 10, "est_test_lines": 10,
        "change": "Does a thing. Tested.",
        "predicted_flags": [], "depends_on": list(deps), "floor": False,
        "first_wave": not deps, "stack_recommended": None,
    }


def built(tmp_path):
    ids = ["S1", "S2"]
    files = {
        "specs": [spec("S1"), spec("S2", ["S1"])],
        "scores": {i: {"complexity": 3, "explanation": "x", "review_flags": []}
                   for i in ids},
        "gates": {i: {"size_label": "S", "review_label": "Quick review",
                      "band": "green", "band_reason": "ok", "flags": []}
                  for i in ids},
    }
    for k, v in files.items():
        (tmp_path / f"{k}.json").write_text(json.dumps(v))
    r = run("build", "--seed", "docs/seeds/20261202-0000-demo.json",
            "--verdict", "split", "--specs", tmp_path / "specs.json",
            "--scores", tmp_path / "scores.json",
            "--gates", tmp_path / "gates.json",
            "--out-dir", tmp_path / "out")
    assert r.returncode == 0, r.stderr
    return Path(r.stdout.strip())


def test_build_valid(tmp_path):
    out = built(tmp_path)
    assert out.name == "20261202-0000-demo.json"
    assert run("validate", out).returncode == 0


def test_pending_and_set_ticket_url(tmp_path):
    out = built(tmp_path)
    assert run("pending", out).stdout.split() == ["S1", "S2"]
    assert run("set-ticket-url", out, "--slice", "S2",
               "--url", "https://x/2").returncode == 0
    assert run("pending", out).stdout.split() == ["S1"]


def test_set_parent(tmp_path):
    out = built(tmp_path)
    assert run("set-parent", out, "--id", "ENG-1", "--url", "https://x/p",
               "--drafted").returncode == 0
    assert json.loads(out.read_text())["parent_ticket"]["drafted"] is True


def test_invalid_edit_keeps_urls(tmp_path):
    out = built(tmp_path)
    run("set-ticket-url", out, "--slice", "S2", "--url", "https://x/2")
    data = json.loads(out.read_text())
    data["verdict"] = "bogus"
    out.write_text(json.dumps(data))
    r = run("set-ticket-url", out, "--slice", "S1", "--url", "https://x/1")
    assert r.returncode != 0
    after = json.loads(out.read_text())
    assert after["slices"][1]["ticket_url"] == "https://x/2"
    assert after["slices"][0]["ticket_url"] is None


def test_build_missing_gate_fails_and_writes_nothing(tmp_path):
    built(tmp_path)
    gates = json.loads((tmp_path / "gates.json").read_text())
    del gates["S2"]
    (tmp_path / "gates.json").write_text(json.dumps(gates))
    r = run("build", "--seed", "docs/seeds/20261202-0000-demo.json", "--verdict", "split",
            "--specs", tmp_path / "specs.json", "--scores", tmp_path / "scores.json",
            "--gates", tmp_path / "gates.json", "--out-dir", tmp_path / "fresh")
    assert r.returncode != 0
    assert "missing score or gate for S2" in r.stderr
    assert not list(tmp_path.glob("fresh/*"))


def test_invalid_fresh_build_leaves_no_file(tmp_path):
    built(tmp_path)
    gates = json.loads((tmp_path / "gates.json").read_text())
    gates["S1"]["band"] = "purple"
    (tmp_path / "gates.json").write_text(json.dumps(gates))
    r = run("build", "--seed", "docs/seeds/20261202-0000-demo.json", "--verdict", "split",
            "--specs", tmp_path / "specs.json", "--scores", tmp_path / "scores.json",
            "--gates", tmp_path / "gates.json", "--out-dir", tmp_path / "fresh")
    assert r.returncode != 0
    assert not list((tmp_path / "fresh").iterdir())
