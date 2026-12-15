import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "slices"))
import ticket_request  # noqa: E402

VALIDATE = ROOT / "scripts" / "shared" / "validate-schema.sh"
REQ_SCHEMA = ROOT / "contracts" / "slice-ticket-request-schema.json"
RES_SCHEMA = ROOT / "contracts" / "slice-ticket-result-schema.json"
SEED_PATH = "docs/seeds/20261202-1100-add-export-pipeline.json"


def _slice(sid, title, deps, band="green", flags=()):
    return {
        "id": sid, "title": title, "files": [], "est_code_lines": 180, "est_test_lines": 100,
        "change": "Adds the thing. Tests cover it.", "predicted_flags": list(flags),
        "depends_on": deps, "floor": False, "first_wave": not deps, "stack_recommended": None,
        "score": {"complexity": 4, "explanation": "SCORER-EXPLANATION-TEXT", "review_flags": []},
        "flags": [], "size_label": "M", "review_label": "Standard review", "band": band,
        "band_reason": "reason", "ticket_url": None,
    }


@pytest.fixture
def docs():
    slices = {
        "schema_version": "1", "producer": "to-slices", "source_seed": SEED_PATH,
        "generated_at": "2026-12-02T11:15:00Z", "verdict": "split",
        "parent_ticket": {"id": "ENG-1234", "url": "https://x/ENG-1234", "drafted": True},
        "slices": [_slice("S1", "Add export table", []), _slice("S2", "Add export service", ["S1"], flags=["auth"]),
                   _slice("S3", "Expose export endpoint", ["S2"])],
    }
    seed = {"evidence": "Exports time out for large firms. Support gets weekly complaints. A third sentence."}
    return slices, seed


def _validate(schema, data, tmp_path):
    f = tmp_path / "inst.json"
    f.write_text(json.dumps(data))
    return subprocess.run(["bash", str(VALIDATE), "--instance", str(schema), str(f)],
                          capture_output=True, text=True).returncode


def test_request_validates_and_body_shape(docs, tmp_path):
    slices, seed = docs
    req = ticket_request.build_request(slices, "S2", seed=seed, ids={"S1": "ENG-1235", "S3": "ENG-1237"})
    assert _validate(REQ_SCHEMA, req, tmp_path) == 0
    body = req["body"]
    assert "Size budget: green, about 180 code lines or fewer, expected flags: auth" in body
    assert "## Out of scope" in body and "ENG-1235" in body and "ENG-1237" in body
    assert "Exports time out for large firms. Support gets weekly complaints." in body
    assert "third sentence" not in body
    assert req["parent"] == "ENG-1234" and req["blocked_by"] == ["ENG-1235"]
    assert SEED_PATH not in body and "docs/seeds" not in body
    assert "SCORER-EXPLANATION-TEXT" not in body
    assert "{" not in body and "}" not in body and "kickoff" not in body.lower()


def test_cli_output(docs, tmp_path):
    slices, _ = docs
    f = tmp_path / "slices.json"
    f.write_text(json.dumps(slices))
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "slices" / "ticket_request.py"),
                          "--slices", str(f), "--slice", "S1"], capture_output=True, text=True)
    assert out.returncode == 0
    assert _validate(REQ_SCHEMA, json.loads(out.stdout), tmp_path) == 0


@pytest.mark.parametrize("bad", [
    {"op": "create", "body": "x", "parent": None, "blocked_by": []},
    {"op": "stamp", "line": "Sliced: 1 slice → A"},
    {"op": "delete", "title": "x"},
])
def test_invalid_requests_fail(bad, tmp_path):
    assert _validate(REQ_SCHEMA, bad, tmp_path) != 0


def _criteria_section(body):
    return body.split("## Acceptance criteria\n")[1].split("\n\n")[0]


def test_criteria_share_replaces_change_sentences(docs):
    slices, seed = docs
    req = ticket_request.build_request(slices, "S2", seed=seed, shares={"S2": ["Export runs async"]})
    assert _criteria_section(req["body"]) == "- Export runs async"


def test_single_slice_uses_seed_success_metrics(docs):
    slices, seed = docs
    slices["slices"] = slices["slices"][:1]
    req = ticket_request.build_request(slices, "S1", seed=dict(seed, success_metrics=["p95 under 5s"]))
    assert _criteria_section(req["body"]) == "- p95 under 5s"


def test_result_schema_rejects_bad_status(tmp_path):
    bad = {"op": "create", "status": "nope", "ticket_id": None, "url": None, "error": None}
    assert _validate(RES_SCHEMA, bad, tmp_path) != 0


def test_abbreviation_does_not_end_a_sentence():
    assert ticket_request.sentences("Use a cache, e.g. Redis. Then ship.") == [
        "Use a cache, e.g. Redis.", "Then ship."]


@pytest.mark.parametrize("bad", [
    {"op": "create", "title": "x", "body": "b", "parent": "--web", "blocked_by": []},
    {"op": "create", "title": "x", "body": "b", "parent": None, "blocked_by": ["12\n13"]},
    {"op": "create", "title": "x", "body": "b", "parent": None, "blocked_by": ["o/r/issues/3"]},
    {"op": "stamp", "ticket_id": "--web", "line": "Sliced: 1 slice"},
    {"op": "stamp", "ticket_id": "5", "line": "no colon here"},
])
def test_unsafe_ids_and_lines_fail(bad, tmp_path):
    assert _validate(REQ_SCHEMA, bad, tmp_path) != 0
