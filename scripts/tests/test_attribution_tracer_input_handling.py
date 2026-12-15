"""Characterization tests for how attribution-tracer handles its inputs.

These pin the agent contract: which inputs are required, which are optional, how the seed is
found when seed_path is missing, and what happens when no seed or tasks file can be reached. When
seed_path and tasks_path are both omitted, the tracer is left on the `improves: null` path.
"""

import pathlib
import re

import pytest

SHARED = pathlib.Path(__file__).resolve().parents[3] / "claude-code-shared"
AGENT_FILE = SHARED / "agents" / "learning" / "attribution-tracer.md"


@pytest.fixture(scope="module")
def content():
    return AGENT_FILE.read_text()


def _section(text, start, end):
    return text.split(start, 1)[1].split(end, 1)[0]


def _bullets(block):
    return re.findall(r"^- `([a-z_]+)`", block, flags=re.M)


class TestInputContractShape:
    def test_required_inputs(self, content):
        block = _section(content, "**Required:**", "**Optional")
        assert _bullets(block) == ["issue_description", "fix", "transcript_path"]

    def test_optional_inputs(self, content):
        block = _section(content, "**Optional", "## Output contract")
        assert _bullets(block) == ["seed_path", "tasks_path", "branch", "pr_url"]

    def test_seed_and_tasks_paths_are_optional_not_required(self, content):
        required = _section(content, "**Required:**", "**Optional")
        assert "seed_path" not in required
        assert "tasks_path" not in required


class TestSeedResolution:
    def test_seed_found_from_tasks_source_ref_when_seed_path_absent(self, content):
        layer2 = _section(content, "### Layer 2", "### Layer 3")
        assert "source.ref" in layer2
        assert "even if `seed_path` was not explicitly provided" in layer2

    def test_layer3_reads_seed_from_seed_path_or_tasks_ref(self, content):
        layer3 = _section(content, "### Layer 3", "### Layer 4")
        assert "`seed_path`" in layer3
        assert "tasks_path.source.ref" in layer3

    def test_doc_paths_route_through_resolve_ref(self, content):
        layer2 = _section(content, "### Layer 2", "### Layer 3")
        layer3 = _section(content, "### Layer 3", "### Layer 4")
        assert "resolve-ref.sh" in layer2
        assert "resolve-ref.sh" in layer3

    def test_missing_tasks_path_is_treated_as_not_provided(self, content):
        layer2 = _section(content, "### Layer 2", "### Layer 3")
        assert "treat as if tasks_path was not provided" in layer2


class TestDeadEndBehaviour:
    def test_no_seed_no_tasks_yields_improves_null_candidate(self, content):
        step2 = _section(content, "## Step 2", "### Propose")
        assert "no seed, no tasks file" in step2
        assert "`improves: null`" in step2
        assert "`confidence: candidate`" in step2

    def test_never_blames_unsupported_target(self, content):
        assert "Never blame a specific target you cannot support" in content

    def test_unreadable_transcript_fails_fast_before_any_layer(self, content):
        step0 = _section(content, "## Step 0", "## Step 1")
        assert "NOT WRITTEN: transcript_path missing or unreadable" in step0
        assert "Do not spawn the artifact-grounding-judge" in step0

    def test_trace_block_carries_seed_and_tasks_when_known(self, content):
        assert '"seed": "<seed path if known, else omit>"' in content
        assert '"tasks": "<tasks path if known, else omit>"' in content
