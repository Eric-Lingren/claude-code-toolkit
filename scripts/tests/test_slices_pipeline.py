"""End-to-end plan-stage pipeline for /to-slices, with canned scorer outputs.

Runs check_seed, bot_config, path_flags, gate, deps and slices_file build in
the order SKILL.md names them.
"""

import json
import pathlib
import subprocess
import sys

SHARED = pathlib.Path(__file__).resolve().parents[2]
SLICES = SHARED / "scripts" / "slices"
SKILL = SHARED / "skills" / "to-slices" / "SKILL.md"


def run(script, *args, stdin=None):
    r = subprocess.run([sys.executable, str(SLICES / script), *map(str, args)],
                       capture_output=True, text=True, input=stdin)
    assert r.returncode == 0, f"{script}: {r.stderr}{r.stdout}"
    return r.stdout


def write(path, data):
    path.write_text(json.dumps(data))
    return path


def seed():
    return {
        "schema_version": "4", "producer": "to-seed", "source": None,
        "title": "Demo seed", "slug": "demo-seed",
        "created": "2026-12-02T00:00:00Z", "status": "ready",
        "summary": "A summary.", "decisions": ["Decide one thing"],
        "open_threads": [], "next_action": "Run /to-slices",
    }


def spec(sid, lines, deps=(), path=None):
    return {
        "id": sid, "title": f"Slice {sid}",
        "files": [{"path": path or f"src/{sid.lower()}.py", "kind": "new"}],
        "est_code_lines": lines, "est_test_lines": 20,
        "change": "Does one thing. Tested.",
        "predicted_flags": [], "depends_on": list(deps), "floor": False,
        "first_wave": False, "stack_recommended": None,
    }


def pipeline(tmp_path, specs, canned):
    seed_path = write(tmp_path / "20261202-0000-demo-seed.json", seed())
    assert run("check_seed.py", seed_path).strip() == "demo-seed"

    repo = tmp_path / "repo"
    repo.mkdir()
    bot = json.loads(run("bot_config.py", "--repo", repo))
    assert bot["source"] == "defaults"
    bot_path = write(tmp_path / "bot.json", bot)

    scores, gates = {}, {}
    for s in specs:
        sid = s["id"]
        spec_path = write(tmp_path / f"{sid}-spec.json", s)
        flags = json.loads(run("path_flags.py", spec_path))
        flags_path = write(tmp_path / f"{sid}-flags.json", flags)
        scores[sid] = canned[sid]
        scorer = {"score": canned[sid]["complexity"],
                  "flags": canned[sid]["review_flags"]}
        gates[sid] = json.loads(run(
            "gate.py", "--thresholds", bot_path, "--spec", spec_path,
            "--scorer", write(tmp_path / f"{sid}-scorer.json", scorer),
            "--path-flags", flags_path))

    deps = json.loads(run("deps.py", write(tmp_path / "deps.json", specs)))
    for s in specs:
        s["first_wave"] = s["id"] in deps["first_wave"]

    verdict = ("one_pr" if len(specs) == 1 and
               gates[specs[0]["id"]]["band"] == "green" else "split")
    out = run("slices_file.py", "build", "--seed", seed_path,
              "--verdict", verdict,
              "--specs", write(tmp_path / "specs.json", specs),
              "--scores", write(tmp_path / "scores.json", scores),
              "--gates", write(tmp_path / "gates.json", gates),
              "--out-dir", tmp_path / "out").strip()
    run("slices_file.py", "validate", out)
    return json.loads(pathlib.Path(out).read_text()), deps


def canned(score):
    return {"complexity": score, "explanation": "canned", "review_flags": []}


def test_split_pipeline_bands_and_first_wave(tmp_path):
    specs = [spec("S1", 40), spec("S2", 120, ["S1"]), spec("S3", 350, ["S1"])]
    data, deps = pipeline(tmp_path, specs,
                          {"S1": canned(1), "S2": canned(3), "S3": canned(4)})
    assert data["verdict"] == "split"
    assert data["producer"] == "to-slices"
    bands = {s["id"]: s["band"] for s in data["slices"]}
    assert bands == {"S1": "green", "S2": "yellow", "S3": "red"}
    assert deps["first_wave"] == ["S1"]
    waves = {s["id"]: s["first_wave"] for s in data["slices"]}
    assert waves == {"S1": True, "S2": False, "S3": False}


def test_one_green_slice_is_one_pr(tmp_path):
    data, _ = pipeline(tmp_path, [spec("S1", 30)], {"S1": canned(1)})
    assert data["verdict"] == "one_pr"
    assert data["slices"][0]["band"] == "green"


def test_skill_names_every_script_and_has_no_inline_validation():
    text = SKILL.read_text()
    for name in ("check_seed.py", "bot_config.py", "path_flags.py",
                 "gate.py", "deps.py", "slices_file.py"):
        assert name in text
    for banned in ("jsonschema", "import json", "python3 -c", "json.loads"):
        assert banned not in text
