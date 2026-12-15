"""Tests for attribution-tracer.md agent contract."""

import pathlib
import re
import pytest

SHARED = pathlib.Path(__file__).resolve().parents[3] / "claude-code-shared"
AGENT_FILE = SHARED / "agents" / "learning" / "attribution-tracer.md"


@pytest.fixture(scope="module")
def content():
    return AGENT_FILE.read_text()


class TestFileExists:
    def test_agent_file_exists(self):
        assert AGENT_FILE.exists(), f"Not found: {AGENT_FILE}"


class TestInputContract:
    def test_specifies_issue_description_input(self, content):
        assert "issue_description" in content

    def test_specifies_fix_input(self, content):
        assert "fix" in content

    def test_specifies_transcript_path_input(self, content):
        assert "transcript_path" in content

    def test_specifies_optional_seed_path(self, content):
        assert "seed_path" in content

    def test_specifies_optional_tasks_path(self, content):
        assert "tasks_path" in content

    def test_specifies_optional_branch(self, content):
        assert "branch" in content

    def test_specifies_optional_pr_url(self, content):
        assert "pr_url" in content


class TestOutputContract:
    def test_specifies_v2_attribution_record_output(self, content):
        assert "attribution" in content

    def test_specifies_pre_grounding_output(self, content):
        # Draft goes to artifact-grounding-judge before writing
        assert "artifact-grounding-judge" in content


class TestProvenanceChain:
    def test_describes_transcript_handoff_step(self, content):
        assert "transcript" in content.lower()

    def test_describes_tasks_file_step(self, content):
        assert "tasks" in content.lower()

    def test_describes_seed_step(self, content):
        assert "seed" in content.lower()

    def test_describes_code_diff_step(self, content):
        assert "diff" in content.lower() or "pr" in content.lower() or "branch" in content.lower()

    def test_provenance_chain_order_transcript_before_tasks(self, content):
        transcript_pos = content.lower().find("transcript")
        tasks_pos = content.lower().find("tasks")
        assert transcript_pos < tasks_pos, "transcript handoff step should appear before tasks step"


class TestCauseVocabulary:
    def test_includes_requirement_lost_between_docs(self, content):
        assert "requirement_lost_between_docs" in content

    def test_includes_context_lost_in_handoff(self, content):
        assert "context_lost_in_handoff" in content

    def test_includes_other_escape_hatch(self, content):
        assert "other" in content

    def test_includes_cause_label_for_other(self, content):
        assert "cause_label" in content


class TestDemoteOnDoubt:
    def test_includes_demote_on_doubt_rule(self, content):
        lower = content.lower()
        assert "demote" in lower or "candidate" in lower

    def test_candidate_confidence_mentioned(self, content):
        assert "candidate" in content

    def test_improves_null_when_uncertain(self, content):
        assert "null" in content


class TestEscapePointProposal:
    """The tracer proposes escape_point {path, section} alongside improves."""

    def test_instructs_emitting_escape_point(self, content):
        assert "escape_point" in content

    def test_escape_point_has_path_and_section(self, content):
        assert '"path"' in content
        assert '"section"' in content

    def test_escape_point_emitted_alongside_improves(self, content):
        step2 = content.split("## Step 2")[1].split("## Step 3")[0]
        assert "escape_point" in step2
        assert "improves" in step2

    def test_null_section_allowed(self, content):
        step2 = content.split("## Step 2")[1].split("## Step 3")[0]
        assert "section" in step2 and "null" in step2

    def test_names_nearest_heading_from_provenance_walk(self, content):
        assert "heading" in content.lower()

    def test_log_learning_validates_proposal(self, content):
        assert "log-learning.py" in content
        assert "validates" in content.lower() or "validated" in content.lower()


def _known_names():
    skills = {path.name for path in (SHARED / "skills").iterdir() if path.is_dir()}
    agents = {path.stem for path in (SHARED / "agents").rglob("*.md")}
    return skills | agents


def _escape_point_names(content):
    """Names the tracer prompt gives as escape-point layers: the slug-mapping bullets and the layer 4 list."""
    names = set()
    in_mapping = False
    for line in content.splitlines():
        if line.startswith("Map the escape point to a slug"):
            in_mapping = True
            continue
        if in_mapping:
            if not line.startswith("- "):
                if names:
                    in_mapping = False
                continue
            tail = re.search(r"escape point (?:is|may be) (.*)", line)
            if tail:
                names.update(re.findall(r"`([a-z0-9][a-z0-9-]*)`", tail.group(1)))
        layer = re.search(r"implementation layer \(([^)]*)\)", line)
        if layer:
            text = layer.group(1).replace("or the implementing skill", "")
            names.update(re.findall(r"[a-z][a-z0-9-]+", text))
    return names


class TestEscapePointNamesExist:
    def test_mapping_names_are_extracted(self, content):
        names = _escape_point_names(content)
        assert {"to-tasks", "tdd", "grill-me", "grill-with-docs"} <= names

    def test_every_named_skill_or_agent_exists(self, content):
        missing = sorted(name for name in _escape_point_names(content) if name not in _known_names())
        assert not missing, f"escape-point names with no skill/agent: {missing}"

    def test_no_run_tasks_reference(self, content):
        assert "run-tasks" not in content

    def test_implementation_layer_names_build_code(self, content):
        assert "(build-code, tdd, or the implementing skill)" in content
        assert "escape point is `build-code` or `tdd`" in content


def _step2(content):
    return content.split("## Step 2")[1].split("## Step 3")[0]


def _gate_bullets(content):
    block = _step2(content).split("### Name the gate")[1].split("### Propose")[0]
    return [line for line in block.splitlines() if line.startswith("- ")]


class TestAlwaysNamesAnOwner:
    def test_null_allowed_only_when_trace_is_gone(self, content):
        step2 = _step2(content)
        assert "only when the trace is truly gone" in step2
        assert "`trace gone:`" in step2
        assert "invalid" in step2

    def test_step4_and_template_carry_the_rule(self, content):
        step4 = content.split("## Step 4")[1].split("## Step 5")[0]
        assert "truly gone" in step4 and "trace gone:" in step4
        assert "null only when the trace is truly gone" in content

    def test_requirement_class_maps_to_to_seed_or_to_tasks(self, content):
        bullet = next(text for text in _gate_bullets(content) if "Missing requirement" in text)
        assert "`to-seed`" in bullet and "`to-tasks`" in bullet

    def test_reviewer_class_maps_to_pr_code_review_checklist(self, content):
        bullet = next(text for text in _gate_bullets(content) if "reviewer should flag" in text)
        assert "`pr-code-review`" in bullet and "checklist rule" in bullet

    def test_writer_class_maps_to_tdd_or_build_code(self, content):
        bullet = next(text for text in _gate_bullets(content) if "code writer should avoid" in text)
        assert "`tdd`" in bullet and "`build-code`" in bullet

    def test_gate_names_exist(self, content):
        names = set()
        for bullet in _gate_bullets(content):
            names.update(re.findall(r"`([a-z][a-z0-9-]+)`", bullet.split(":", 1)[1] if ":" in bullet else bullet))
        assert {"to-seed", "to-tasks", "pr-code-review", "tdd", "build-code"} <= names
        assert {"to-seed", "to-tasks", "pr-code-review", "tdd", "build-code"} <= _known_names()
