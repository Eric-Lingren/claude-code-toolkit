"""Tests for update-learning.py and the rejected/merged_sha/reason/clustered schema extension."""

import json
import os
import pathlib
import subprocess
import sys

import pytest
from jsonschema import Draft7Validator

DOTFILES = pathlib.Path(__file__).resolve().parents[3]
SHARED = DOTFILES / "claude-code-shared"
SCHEMA = SHARED / "contracts" / "learning-schema.json"
CONTRACT = SHARED / "contracts" / "learning-contract.md"
UPDATE = SHARED / "scripts" / "learning" / "update-learning.py"
REAL_JSONL = SHARED / "learnings" / "unified-learnings.jsonl"

ROW_ID = "11111111-2222-4333-8444-555555555555"

BASE_ROW = {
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


@pytest.fixture(scope="module")
def validator():
    return Draft7Validator(json.loads(SCHEMA.read_text()))


@pytest.fixture
def dest(tmp_path):
    row = dict(BASE_ROW)
    (tmp_path / "unified-learnings.jsonl").write_text(json.dumps(row) + "\n")
    return tmp_path


def run_update(dest, *args):
    env = dict(os.environ, LOG_LEARNING_DEST=str(dest))
    return subprocess.run(
        [sys.executable, str(UPDATE), "--id", ROW_ID, *args],
        capture_output=True, text=True, env=env,
    )


def read_row(dest):
    lines = [line for line in (dest / "unified-learnings.jsonl").read_text().splitlines() if line.strip()]
    assert len(lines) == 1
    return json.loads(lines[0])


class TestRejected:
    def test_sets_rejected_with_reason(self, dest, validator):
        result = run_update(dest, "--status", "rejected", "--reason", "Closed: not worth the churn")
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["status"] == "rejected"
        assert row["reason"] == "Closed: not worth the churn"
        assert list(validator.iter_errors(row)) == []

    def test_rejected_without_reason_fails(self, dest):
        result = run_update(dest, "--status", "rejected")
        assert result.returncode == 1
        assert "reason" in result.stderr
        assert "status" not in read_row(dest)

    def test_schema_rejected_requires_reason(self, validator):
        row = dict(BASE_ROW, status="rejected")
        assert list(validator.iter_errors(row)) != []

    def test_empty_reason_fails(self, dest):
        result = run_update(dest, "--status", "rejected", "--reason", "   ")
        assert result.returncode == 1


class TestMergedSha:
    def test_sets_merged_sha_on_applied(self, dest, validator):
        sha = "4c6e70c59d6e7d64f766b58eb2d04dc88011719d"
        result = run_update(dest, "--status", "applied", "--merged-sha", sha)
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["status"] == "applied"
        assert row["merged_sha"] == sha
        assert list(validator.iter_errors(row)) == []

    def test_bad_merged_sha_fails(self, dest):
        result = run_update(dest, "--status", "applied", "--merged-sha", "not-a-sha")
        assert result.returncode == 1
        assert "merged_sha" in result.stderr
        assert "status" not in read_row(dest)


class TestClustered:
    def test_row_with_clustered_state_validates(self, validator):
        row = dict(BASE_ROW, status="clustered:123")
        assert list(validator.iter_errors(row)) == []

    @pytest.mark.parametrize("bad", ["clustered:", "clustered:abc", "clustered:0", "clustered:12x", "clustered"])
    def test_malformed_clustered_state_fails(self, validator, bad):
        row = dict(BASE_ROW, status=bad)
        assert list(validator.iter_errors(row)) != []

    def test_cli_sets_clustered(self, dest, validator):
        result = run_update(dest, "--status", "clustered:42")
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["status"] == "clustered:42"
        assert list(validator.iter_errors(row)) == []

    def test_cli_rejects_bad_clustered(self, dest):
        result = run_update(dest, "--status", "clustered:nope")
        assert result.returncode == 1


class TestSchemaStrictness:
    def test_unknown_field_still_fails(self, validator):
        row = dict(BASE_ROW, bogus_field="x")
        assert list(validator.iter_errors(row)) != []

    def test_existing_statuses_still_valid(self, validator):
        for status in ("captured", "applied", "stale", "invalid"):
            assert list(validator.iter_errors(dict(BASE_ROW, status=status))) == []

    def test_unknown_status_fails(self, validator):
        assert list(validator.iter_errors(dict(BASE_ROW, status="bogus"))) != []


class TestExistingRows:
    def test_every_existing_row_validates(self, validator):
        bad = []
        count = 0
        for index, line in enumerate(REAL_JSONL.read_text().splitlines()):
            if not line.strip():
                continue
            count += 1
            errs = list(validator.iter_errors(json.loads(line)))
            if errs:
                bad.append((index + 1, errs[0].message[:80]))
        assert count > 0
        assert bad == []


class TestContractDoc:
    @pytest.fixture(scope="class")
    def doc(self):
        return CONTRACT.read_text()

    def test_documents_new_status_and_fields(self, doc):
        for token in ("rejected", "merged_sha", "reason", "clustered:<issue#>"):
            assert token in doc

    def test_documents_never_re_propose_rule(self, doc):
        assert "never re-proposed" in doc.lower() or "never re-propose" in doc.lower()


class TestPrUrl:
    def test_sets_pr_url_and_process_close(self, dest, validator):
        result = run_update(dest, "--status", "rejected", "--reason", "test close",
                       "--pr-url", "https://github.com/o/r/pull/9", "--process-close")
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["pr_url"] == "https://github.com/o/r/pull/9"
        assert row["pr_process_close"] is True
        assert list(validator.iter_errors(row)) == []

    def test_pr_url_alone_is_a_valid_update(self, dest):
        result = run_update(dest, "--pr-url", "https://github.com/o/r/pull/9")
        assert result.returncode == 0, result.stderr
        assert "pr_process_close" not in read_row(dest)

    def test_empty_pr_url_fails(self, dest):
        assert run_update(dest, "--pr-url", "  ").returncode == 1

    def test_no_process_close_clears_flag(self, dest, validator):
        run_update(dest, "--status", "rejected", "--reason", "test close",
                   "--pr-url", "https://github.com/o/r/pull/9", "--process-close")
        result = run_update(dest, "--status", "applied", "--merged-sha", "abc1234",
                       "--pr-url", "https://github.com/o/r/pull/10", "--no-process-close")
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert "pr_process_close" not in row
        assert row["pr_url"] == "https://github.com/o/r/pull/10"
        assert list(validator.iter_errors(row)) == []

    def test_no_process_close_alone_is_a_valid_update(self, dest):
        assert run_update(dest, "--no-process-close").returncode == 0

    def test_process_close_and_no_process_close_conflict(self, dest):
        assert run_update(dest, "--process-close", "--no-process-close").returncode != 0

    def test_reset_to_captured_clears_flag(self, dest):
        run_update(dest, "--status", "rejected", "--reason", "test close",
                   "--pr-url", "https://github.com/o/r/pull/9", "--process-close")
        assert read_row(dest)["pr_process_close"] is True
        result = run_update(dest, "--status", "captured")
        assert result.returncode == 0, result.stderr
        assert "pr_process_close" not in read_row(dest)

    def test_reset_to_captured_clears_applied_quote(self, dest):
        result = run_update(dest, "--status", "applied", "--applied-quote", "old quote")
        assert result.returncode == 0, result.stderr
        assert read_row(dest)["applied_quote"] == "old quote"
        result = run_update(dest, "--status", "captured")
        assert result.returncode == 0, result.stderr
        assert "applied_quote" not in read_row(dest)

    def test_reset_to_captured_with_process_close_keeps_explicit_flag(self, dest):
        result = run_update(dest, "--status", "captured", "--process-close")
        assert result.returncode == 0, result.stderr
        assert read_row(dest)["pr_process_close"] is True


class TestMultiId:
    ID2 = "22222222-3333-4444-8555-666666666666"

    def _two(self, tmp_path):
        rows = [dict(BASE_ROW), dict(BASE_ROW, id=self.ID2)]
        (tmp_path / "unified-learnings.jsonl").write_text("".join(json.dumps(learning_row) + "\n" for learning_row in rows))

    def _run(self, tmp_path, *args):
        env = dict(os.environ, LOG_LEARNING_DEST=str(tmp_path))
        return subprocess.run([sys.executable, str(UPDATE), *args], capture_output=True, text=True, env=env)

    def test_repeated_id_updates_all_in_one_write(self, tmp_path):
        self._two(tmp_path)
        result = self._run(tmp_path, "--id", ROW_ID, "--id", self.ID2, "--pr-url", "https://x/pull/1")
        assert result.returncode == 0, result.stderr
        rows = [json.loads(line) for line in (tmp_path / "unified-learnings.jsonl").read_text().splitlines()]
        assert [row["pr_url"] for row in rows] == ["https://x/pull/1"] * 2

    def test_missing_id_writes_nothing(self, tmp_path):
        self._two(tmp_path)
        before = (tmp_path / "unified-learnings.jsonl").read_text()
        result = self._run(tmp_path, "--id", ROW_ID, "--id", "nope", "--pr-url", "https://x/pull/1")
        assert result.returncode == 1
        assert (tmp_path / "unified-learnings.jsonl").read_text() == before


class TestRetarget:
    ID2 = "22222222-3333-4444-8555-666666666666"
    ID3 = "33333333-4444-4555-8666-777777777777"

    def _three(self, tmp_path):
        rows = [dict(BASE_ROW, improves=None), dict(BASE_ROW, id=self.ID2, improves=None),
                dict(BASE_ROW, id=self.ID3, improves=None)]
        (tmp_path / "unified-learnings.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def _run(self, tmp_path, *args):
        env = dict(os.environ, LOG_LEARNING_DEST=str(tmp_path))
        return subprocess.run([sys.executable, str(UPDATE), *args], capture_output=True, text=True, env=env)

    def _rows(self, tmp_path):
        return [json.loads(line) for line in (tmp_path / "unified-learnings.jsonl").read_text().splitlines()]

    def test_each_id_gets_its_own_slug_in_one_write(self, tmp_path):
        self._three(tmp_path)
        result = self._run(tmp_path, "--retarget", f"{ROW_ID}=alpha", "--retarget", f"{self.ID2}=beta",
                           "--retarget", f"{self.ID3}=alpha")
        assert result.returncode == 0, result.stderr
        rows = self._rows(tmp_path)
        assert [r["improves"] for r in rows] == ["alpha", "beta", "alpha"]
        assert {r["improves_type"] for r in rows} == {"skill"}

    def test_bad_slug_writes_nothing(self, tmp_path):
        self._three(tmp_path)
        before = (tmp_path / "unified-learnings.jsonl").read_text()
        result = self._run(tmp_path, "--retarget", f"{ROW_ID}=alpha", "--retarget", f"{self.ID2}=../bad")
        assert result.returncode == 1
        assert (tmp_path / "unified-learnings.jsonl").read_text() == before

    def test_missing_id_writes_nothing(self, tmp_path):
        self._three(tmp_path)
        before = (tmp_path / "unified-learnings.jsonl").read_text()
        result = self._run(tmp_path, "--retarget", f"{ROW_ID}=alpha", "--retarget", "nope=beta")
        assert result.returncode == 1
        assert (tmp_path / "unified-learnings.jsonl").read_text() == before

    def test_malformed_pair_is_refused(self, tmp_path):
        self._three(tmp_path)
        result = self._run(tmp_path, "--retarget", "no-equals-sign")
        assert result.returncode == 1


class TestAppliedQuote:
    def test_persists_and_validates(self, dest, validator):
        result = run_update(dest, "--status", "applied", "--applied-quote", "  Check for jq first  ")
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["applied_quote"] == "Check for jq first"
        assert row["status"] == "applied"
        assert list(validator.iter_errors(row)) == []

    def test_alone_is_a_valid_update(self, dest):
        assert run_update(dest, "--applied-quote", "q").returncode == 0
        assert read_row(dest)["applied_quote"] == "q"

    @pytest.mark.parametrize("bad", ["", "   ", "two\nlines", "x" * 201])
    def test_malformed_value_is_rejected_and_nothing_written(self, dest, bad):
        result = run_update(dest, "--applied-quote", bad)
        assert result.returncode == 1
        assert "applied-quote" in result.stderr or "applied_quote" in result.stderr
        assert "applied_quote" not in read_row(dest)

    def test_schema_rejects_malformed_values(self, validator):
        for bad in ["", "a\nb", "trailing\n", "x" * 201, 5, "   "]:
            row = dict(BASE_ROW, applied_quote=bad)
            assert list(validator.iter_errors(row)), repr(bad)
        assert list(validator.iter_errors(dict(BASE_ROW, applied_quote="x" * 200))) == []

    def test_contract_documents_the_field(self):
        assert "`applied_quote`" in CONTRACT.read_text()


class TestAppliedAt:
    def test_round_trips_and_validates(self, dest, validator):
        result = run_update(dest, "--status", "applied", "--applied-at", "2026-11-17T18:30:00Z")
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["applied_at"] == "2026-11-17T18:30:00Z"
        assert row["status"] == "applied"
        assert list(validator.iter_errors(row)) == []

    def test_alone_is_a_valid_update(self, dest):
        assert run_update(dest, "--applied-at", "2026-11-17T18:30:00.123Z").returncode == 0
        assert read_row(dest)["applied_at"] == "2026-11-17T18:30:00.123Z"

    @pytest.mark.parametrize("bad", ["", "   ", "yesterday", "2026-11-17", "2026-11-17 18:30:00Z", "2026-11-17T18:30:00"])
    def test_malformed_value_is_rejected_and_nothing_written(self, dest, bad):
        result = run_update(dest, "--applied-at", bad)
        assert result.returncode == 1
        assert "applied-at" in result.stderr or "applied_at" in result.stderr
        assert "applied_at" not in read_row(dest)

    @pytest.mark.parametrize("bad", ["2026-11-17T18:30:00Z\n", "2026-11-17T18:30:00Z\nx"])
    def test_iso_utc_pattern_rejects_trailing_newline(self, bad):
        import importlib.util
        spec = importlib.util.spec_from_file_location("update_learning", UPDATE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert not mod.ISO_UTC.fullmatch(bad)
        assert mod.ISO_UTC.fullmatch("2026-11-17T18:30:00Z")

    def test_schema_rejects_malformed_values(self, validator):
        for bad in ["", "soon", "2026-11-17", 5, None]:
            assert list(validator.iter_errors(dict(BASE_ROW, applied_at=bad))), repr(bad)
        assert list(validator.iter_errors(dict(BASE_ROW, applied_at="2026-11-17T18:30:00Z"))) == []

    def test_legacy_applied_row_without_applied_at_validates_and_is_not_modified(self, tmp_path, validator):
        legacy = dict(BASE_ROW, status="applied", merged_sha="abcdef1")
        assert list(validator.iter_errors(legacy)) == []
        other = dict(BASE_ROW, id="99999999-2222-4333-8444-555555555555")
        original = json.dumps(legacy) + "\n" + json.dumps(other) + "\n"
        (tmp_path / "unified-learnings.jsonl").write_text(original)
        env = dict(os.environ, LOG_LEARNING_DEST=str(tmp_path))
        result = subprocess.run([sys.executable, str(UPDATE), "--id", other["id"], "--status", "applied",
                                 "--applied-at", "2026-11-17T18:30:00Z"], capture_output=True, text=True, env=env)
        assert result.returncode == 0, result.stderr
        lines = (tmp_path / "unified-learnings.jsonl").read_text().splitlines()
        assert json.loads(lines[0]) == legacy
        assert "applied_at" not in json.loads(lines[0])
        assert json.loads(lines[1])["applied_at"] == "2026-11-17T18:30:00Z"

    def test_reset_to_captured_clears_applied_at(self, dest):
        assert run_update(dest, "--status", "applied", "--applied-at", "2026-11-17T18:30:00Z").returncode == 0
        assert run_update(dest, "--status", "captured").returncode == 0
        assert "applied_at" not in read_row(dest)

    def test_contract_documents_the_field(self):
        assert "`applied_at`" in CONTRACT.read_text()


class TestFailedRunFlagsRejected:
    """update-learning has no failed-run counter and never flips a row to needs-human-review on its own."""

    @pytest.mark.parametrize("args", [("--record-failed-run",), ("--status", "captured", "--record-failed-run"),
                                      ("--status", "captured", "--failed-run-limit", "2")])
    def test_failed_run_flags_fail_and_write_nothing(self, dest, args):
        before = (dest / "unified-learnings.jsonl").read_text()
        result = run_update(dest, *args)
        assert result.returncode != 0
        assert "unrecognized arguments" in result.stderr
        assert (dest / "unified-learnings.jsonl").read_text() == before

    def test_status_needs_human_review_can_still_be_set_by_hand(self, dest):
        result = run_update(dest, "--status", "needs-human-review")
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["status"] == "needs-human-review" and "failed_runs" not in row



class TestTriagedAt:
    def test_stamps_and_validates(self, dest, validator):
        assert run_update(dest, "--triaged-at", "2026-11-17T18:30:00Z").returncode == 0
        row = read_row(dest)
        assert row["triaged_at"] == "2026-11-17T18:30:00Z"
        assert list(validator.iter_errors(row)) == []

    @pytest.mark.parametrize("bad", ["", "yesterday", "2026-11-17"])
    def test_malformed_value_rejected(self, dest, bad):
        assert run_update(dest, "--triaged-at", bad).returncode == 1
        assert "triaged_at" not in read_row(dest)

    def test_schema_rejects_malformed_and_accepts_valid(self, validator):
        assert list(validator.iter_errors(dict(BASE_ROW, triaged_at="soon")))
        assert list(validator.iter_errors(dict(BASE_ROW, triaged_at="2026-11-17T18:30:00Z"))) == []

    def test_contract_documents_the_field(self):
        assert "`triaged_at`" in CONTRACT.read_text()


class TestConfidence:
    def test_promotes_candidate_to_confirmed(self, dest, validator):
        assert run_update(dest, "--confidence", "candidate").returncode == 0
        assert run_update(dest, "--confidence", "confirmed").returncode == 0
        row = read_row(dest)
        assert row["confidence"] == "confirmed"
        assert list(validator.iter_errors(row)) == []

    @pytest.mark.parametrize("bad", ["", "maybe"])
    def test_invalid_value_rejected(self, dest, bad):
        before = read_row(dest)
        assert run_update(dest, "--confidence", bad).returncode == 1
        assert read_row(dest) == before


class TestCorrectionKind:
    @pytest.mark.parametrize("kind", ["grounding", "process", "unsorted"])
    def test_known_kind_is_written(self, dest, validator, kind):
        result = run_update(dest, "--correction-kind", kind)
        assert result.returncode == 0, result.stderr
        row = read_row(dest)
        assert row["correction_kind"] == kind
        assert list(validator.iter_errors(row)) == []

    @pytest.mark.parametrize("bad", ["", "   ", "tooling", "Grounding"])
    def test_anything_else_is_rejected_and_nothing_written(self, dest, bad):
        before = (dest / "unified-learnings.jsonl").read_text()
        result = run_update(dest, "--correction-kind", bad, "--status", "stale")
        assert result.returncode == 1
        assert "correction" in result.stderr
        assert (dest / "unified-learnings.jsonl").read_text() == before
