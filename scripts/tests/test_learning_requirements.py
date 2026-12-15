"""Requirement-ledger fields on the learning schema (requirements, requirements_source,
needs-human-review) and the writers/readers that touch them."""

import copy
import importlib.util
import json
import shutil
import os
import pathlib
import subprocess
import sys

import pytest
from jsonschema import Draft7Validator

DOTFILES = pathlib.Path(__file__).resolve().parents[3]
SHARED = DOTFILES / "claude-code-shared"
SCHEMA = SHARED / "contracts" / "learning-schema.json"
UPDATE = SHARED / "scripts" / "learning" / "update-learning.py"
REAL_JSONL = SHARED / "learnings" / "unified-learnings.jsonl"

ROW_ID = "11111111-2222-4333-8444-555555555555"

OLD_ROW = {
    "schema_version": "2",
    "id": ROW_ID,
    "timestamp": "2026-11-04T12:00:00Z",
    "type": "self",
    "reported_by": "debug",
    "improves": "debug",
    "improves_type": "skill",
    "cause": "general_best_practice",
    "cause_label": None,
    "problem": "Did X wrong.",
    "why_missed": "Not in SKILL.md.",
    "lesson": "Always do Y.",
    "fix": None,
    "evidence": [{"source": "transcript", "ref": "/tmp/t.md", "quote": "do Y"}],
    "confidence": "confirmed",
}

REQS = [
    {"requirement_id": "R1", "text": "Check jq exists before piping.", "source_quote": "command not found: jq"},
    {"requirement_id": "R2", "text": "Fall back to python -m json.tool.", "source_quote": "fall back to python"},
]


@pytest.fixture(scope="module")
def validator():
    return Draft7Validator(json.loads(SCHEMA.read_text()))


def with_reqs(**over):
    row = copy.deepcopy(OLD_ROW)
    row.update({"schema_version": "3", "requirements": copy.deepcopy(REQS), "requirements_source": "fix"})
    row.update(over)
    return row


class TestSchemaRequirements:
    def test_row_with_valid_requirements_validates(self, validator):
        assert list(validator.iter_errors(with_reqs())) == []

    def test_requirement_missing_source_quote_fails(self, validator):
        row = with_reqs()
        del row["requirements"][0]["source_quote"]
        errs = [error.message for error in validator.iter_errors(row)]
        assert any("source_quote" in message for message in errs), errs

    @pytest.mark.parametrize("field", ["requirement_id", "text"])
    def test_requirement_missing_other_fields_fails(self, validator, field):
        row = with_reqs()
        del row["requirements"][1][field]
        assert list(validator.iter_errors(row))

    def test_requirement_unknown_key_fails(self, validator):
        row = with_reqs()
        row["requirements"][0]["extra"] = "x"
        assert list(validator.iter_errors(row))

    def test_empty_requirement_text_fails(self, validator):
        row = with_reqs()
        row["requirements"][0]["text"] = ""
        assert list(validator.iter_errors(row))

    def test_requirements_source_must_be_fix_or_lesson(self, validator):
        assert list(validator.iter_errors(with_reqs(requirements_source="other")))
        assert list(validator.iter_errors(with_reqs(requirements_source="lesson"))) == []

    def test_requirements_require_a_source(self, validator):
        row = with_reqs()
        del row["requirements_source"]
        assert list(validator.iter_errors(row))

    def test_requirements_need_schema_version_3(self, validator):
        assert list(validator.iter_errors(with_reqs(schema_version="2")))

    def test_old_row_without_requirements_validates(self, validator):
        assert list(validator.iter_errors(OLD_ROW)) == []

    def test_every_existing_logged_row_still_validates(self, validator):
        bad = []
        for line_number, line in enumerate(REAL_JSONL.read_text().splitlines(), 1):
            if line.strip() and list(validator.iter_errors(json.loads(line))):
                bad.append(line_number)
        assert bad == []

    def test_schema_has_no_failed_runs_property_and_keeps_the_ledger_fields_and_status(self, validator):
        schema = json.loads(SCHEMA.read_text())
        assert "failed_runs" not in schema["properties"]
        assert "requirements" in schema["properties"] and "requirements_source" in schema["properties"]
        assert "needs-human-review" in json.dumps(schema["properties"]["status"])
        assert list(validator.iter_errors(dict(copy.deepcopy(OLD_ROW), failed_runs=2)))

    def test_no_logged_row_carries_failed_runs(self):
        rows = [json.loads(line) for line in REAL_JSONL.read_text().splitlines() if line.strip()]
        assert [learning_row["id"] for learning_row in rows if "failed_runs" in learning_row] == []

    def test_needs_human_review_is_a_valid_status(self, validator):
        row = copy.deepcopy(OLD_ROW)
        row["status"] = "needs-human-review"
        assert list(validator.iter_errors(row)) == []


@pytest.fixture
def dest(tmp_path):
    (tmp_path / "unified-learnings.jsonl").write_text(json.dumps(OLD_ROW) + "\n")
    return tmp_path


def run_update(dest, *args):
    env = dict(os.environ, LOG_LEARNING_DEST=str(dest))
    return subprocess.run([sys.executable, str(UPDATE), "--id", ROW_ID, *args],
                          capture_output=True, text=True, env=env)


def read_row(dest):
    lines = [line for line in (dest / "unified-learnings.jsonl").read_text().splitlines() if line.strip()]
    assert len(lines) == 1
    return json.loads(lines[0])


class TestUpdateLearningRequirements:
    def test_writes_requirements_once_and_stamps_version_3(self, dest, validator):
        result = run_update(dest, "--requirements", json.dumps(REQS), "--requirements-source", "fix")
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["requirements"] == REQS
        assert row["requirements_source"] == "fix"
        assert row["schema_version"] == "3"
        assert list(validator.iter_errors(row)) == []

    def test_second_write_is_refused_and_row_is_unchanged(self, dest):
        assert run_update(dest, "--requirements", json.dumps(REQS), "--requirements-source", "fix").returncode == 0
        before = (dest / "unified-learnings.jsonl").read_text()
        other = [{"requirement_id": "R9", "text": "Different.", "source_quote": "other"}]
        result = run_update(dest, "--requirements", json.dumps(other), "--requirements-source", "fix")
        assert result.returncode == 1
        assert "already has requirements" in result.stderr
        assert (dest / "unified-learnings.jsonl").read_text() == before

    def test_force_flag_overwrites(self, dest):
        assert run_update(dest, "--requirements", json.dumps(REQS), "--requirements-source", "fix").returncode == 0
        other = [{"requirement_id": "R9", "text": "Different.", "source_quote": "other"}]
        result = run_update(dest, "--requirements", json.dumps(other), "--requirements-source", "lesson",
                       "--force-requirements")
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["requirements"] == other
        assert row["requirements_source"] == "lesson"

    def test_malformed_requirement_writes_nothing(self, dest):
        before = (dest / "unified-learnings.jsonl").read_text()
        bad = [{"requirement_id": "R1", "text": "No quote."}]
        result = run_update(dest, "--requirements", json.dumps(bad), "--requirements-source", "fix")
        assert result.returncode == 1
        assert "source_quote" in result.stderr
        assert (dest / "unified-learnings.jsonl").read_text() == before

    def test_duplicate_requirement_ids_are_refused(self, dest):
        dup = [REQS[0], dict(REQS[1], requirement_id="R1")]
        result = run_update(dest, "--requirements", json.dumps(dup), "--requirements-source", "fix")
        assert result.returncode == 1
        assert "duplicate requirement_id" in result.stderr
        assert "requirements" not in read_row(dest)

    def test_requirements_without_source_is_refused(self, dest):
        result = run_update(dest, "--requirements", json.dumps(REQS))
        assert result.returncode == 1
        assert "--requirements-source" in result.stderr

    def test_not_valid_json_is_refused(self, dest):
        result = run_update(dest, "--requirements", "{nope", "--requirements-source", "fix")
        assert result.returncode == 1
        assert "not valid JSON" in result.stderr

    def test_status_needs_human_review_round_trips(self, dest, validator):
        result = run_update(dest, "--status", "needs-human-review")
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["status"] == "needs-human-review"
        assert list(validator.iter_errors(row)) == []

    def test_requirements_on_row_survive_a_later_status_update(self, dest):
        run_update(dest, "--requirements", json.dumps(REQS), "--requirements-source", "fix")
        result = run_update(dest, "--status", "applied")
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["requirements"] == REQS and row["status"] == "applied"


EVAL_DIR = SHARED / "evals" / "artifact-grounding-judge"
LANE_FIELDS = ("requirements", "requirements_source")


def _row_with_new_fields():
    row = with_reqs(status="needs-human-review")
    row["evidence"] = [{"source": "artifact", "ref": "docs/x.md", "quote": "q"}]
    return row


class TestReadersTolerateNewFields:
    def test_build_cases_reads_rows_with_new_fields_and_keeps_them_out_of_drafts(self, tmp_path, monkeypatch):
        spec = importlib.util.spec_from_file_location("agj_build_cases", EVAL_DIR / "build_cases.py")
        bc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bc)
        learnings = tmp_path / "unified-learnings.jsonl"
        learnings.write_text(json.dumps(_row_with_new_fields()) + "\n")
        monkeypatch.setattr(bc, "LEARNINGS", learnings)
        monkeypatch.setattr(bc, "BASES", {0: [0]})
        monkeypatch.setattr(bc, "pin", lambda ref, quotes: ("dotfiles", ref, "sha:" + ref))
        bases, lock = bc.build_bases()
        rec = bases["b000"]
        assert rec["problem"] == OLD_ROW["problem"]
        for field in LANE_FIELDS:
            assert field not in rec, field
        assert "schema_version" not in rec and "status" not in rec

    @pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
    def test_run_eval_runs_with_a_learnings_file_that_carries_new_fields(self, tmp_path):
        evals = tmp_path / "claude-code-shared" / "evals" / "artifact-grounding-judge"
        evals.mkdir(parents=True)
        shutil.copy(EVAL_DIR / "run-eval.mjs", evals / "run-eval.mjs")
        first_case = (EVAL_DIR / "cases.legacy.jsonl").read_text().splitlines()[0]
        (evals / "cases.legacy.jsonl").write_text(first_case + "\n")
        learnings = tmp_path / "claude-code-shared" / "learnings"
        learnings.mkdir()
        (learnings / "unified-learnings.jsonl").write_text(json.dumps(_row_with_new_fields()) + "\n")
        env = dict(os.environ, EVAL_FAKE="oracle")
        cmd = ["node", str(evals / "run-eval.mjs"), "--flow", str(tmp_path / "flow"), "--variant", "baseline"]
        approve = subprocess.run(cmd + ["--approve-harness"], capture_output=True, text=True, env=env, cwd=tmp_path)
        assert approve.returncode == 0, approve.stderr
        run = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=tmp_path)
        assert run.returncode == 0, run.stderr
        results = (tmp_path / "flow" / "baseline" / "results.jsonl").read_text().splitlines()
        assert len(results) == 1
