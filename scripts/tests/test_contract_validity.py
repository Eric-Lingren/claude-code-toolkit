"""contract_validity: json_schema validity checks for contract-format skills, listed in contract_skills.json."""
import importlib.util
import json
from pathlib import Path

shared = Path(__file__).resolve().parent.parent.parent
lane_dir = shared / "scripts" / "learnings-lane"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"{name}_cv", lane_dir / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cv = _load("contract_validity")
ee = _load("eval_eligibility")


def test_every_listed_schema_path_exists():
    skills = cv.load_contract_skills()
    assert skills
    for skill, rel in skills.items():
        assert (shared / rel).is_file(), f"{skill}: {rel}"
        json.loads((shared / rel).read_text())


def test_listed_skills_are_to_seed_and_to_tasks():
    skills = cv.load_contract_skills()
    assert skills["to-seed"] == "contracts/seed-schema.json"
    assert skills["to-tasks"] == "contracts/task-schema.json"


def test_check_is_json_schema_kind_with_inlined_schema():
    check = cv.validity_check("to-seed")
    assert check["kind"] == "json_schema"
    assert check["schema"]["$id"] == "seed-schema"


def test_invalid_output_fails():
    verdict = cv.check_output("to-seed", json.dumps({"title": "x"}))
    assert verdict["passed"] is False
    assert verdict["kind"] == "json_schema"


def test_non_json_output_fails():
    assert cv.check_output("to-tasks", "not json")["passed"] is False


def _minimal_instance(schema):
    """Smallest instance meeting required keys, built from the schema itself."""
    def build(node):
        t = node.get("type")
        if "enum" in node:
            return node["enum"][0]
        if "const" in node:
            return node["const"]
        if t == "object":
            props = node.get("properties", {})
            return {k: build(props.get(k, {})) for k in node.get("required", [])}
        if t == "array":
            return [build(node.get("items", {})) for _ in range(node.get("minItems", 0))]
        if t == "string":
            return "x" * node.get("minLength", 1)
        if t in ("integer", "number"):
            return node.get("minimum", 1)
        if t == "boolean":
            return True
        return None
    return build(schema)


def test_valid_output_passes():
    schema = cv.validity_check("to-seed")["schema"]
    verdict = cv.check_output("to-seed", json.dumps(_minimal_instance(schema)))
    assert verdict["passed"] is True, verdict["evidence"]


def test_unlisted_skill_raises():
    try:
        cv.validity_check("debug")
    except KeyError:
        return
    raise AssertionError("expected KeyError")


def test_validity_applies_with_fewer_than_three_validity_corrections():
    rows = [{"type": "self", "improves": "to-seed", "improves_type": "skill", "cause": "other",
             "problem": "a thing happened", "lesson": "do better", "id": f"id-{i}"} for i in range(10)]
    info = ee.build_report(rows)["skills"]["to-seed"]
    assert info["kinds"].get("validity", {"count": 0})["count"] < 3
    assert "validity" in info["applies"]
    assert set(cv.load_contract_skills()) == set(ee.CONTRACT_SKILLS)


def test_main_exit_0_on_valid_output(tmp_path, capsys):
    schema = cv.validity_check("to-seed")["schema"]
    out = tmp_path / "out.json"
    out.write_text(json.dumps(_minimal_instance(schema)))
    assert cv.main(["to-seed", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["passed"] is True


def test_main_exit_1_on_invalid_output(tmp_path, capsys):
    out = tmp_path / "out.json"
    out.write_text(json.dumps({"title": "x"}))
    assert cv.main(["to-seed", str(out)]) == 1
    assert json.loads(capsys.readouterr().out)["passed"] is False


def test_main_exit_2_on_bad_argc(capsys):
    assert cv.main([]) == 2
    assert cv.main(["to-seed"]) == 2
    assert cv.main(["to-seed", "a", "b"]) == 2
    assert "Usage" in capsys.readouterr().err


def test_main_exit_2_on_unknown_skill(tmp_path, capsys):
    out = tmp_path / "out.json"
    out.write_text("{}")
    assert cv.main(["debug", str(out)]) == 2
    assert "not a contract-format skill" in capsys.readouterr().err


def test_main_exit_2_on_unreadable_file(tmp_path, capsys):
    assert cv.main(["to-seed", str(tmp_path / "missing.json")]) == 2
    assert "error:" in capsys.readouterr().err
