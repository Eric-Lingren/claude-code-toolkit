"""Tests for the slice path-flag script (slices/path_flags.py)."""

import json
import pathlib
import subprocess
import sys

import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "slices"
sys.path.insert(0, str(SCRIPTS))

import path_flags  # noqa: E402


def spec(*paths):
    return {"files": [{"path": p} for p in paths]}


@pytest.mark.parametrize("path,flag", [
    ("deploy/helm/values.yaml", "infra"),
    ("helm/Chart.yaml", "infra"),
    ("Dockerfile", "infra"),
    ("services/api/Dockerfile", "infra"),
    ("services/api/Dockerfile.prod", "infra"),
    ("app/db/migrations/0042_add_col.py", "migration"),
    ("migrations/001_init.sql", "migration"),
    (".github/workflows/ci.yml", "ci-deploy"),
    (".circleci/config.yml", "ci-deploy"),
    ("package.json", "dependency"),
    ("clients/web/package.json", "dependency"),
    ("pyproject.toml", "dependency"),
    ("app/requirements.txt", "dependency"),
    ("app/prompts/summarize.txt", "llm-prompt"),
    ("CLAUDE.md", "llm-prompt"),
    ("claude-code-shared/skills/foo/SKILL.md", "llm-prompt"),
    (".claude/agents/builder.md", "llm-prompt"),
])
def test_rule_family_flags_example_path(path, flag):
    result = path_flags.flag_paths(spec(path))
    assert [f["name"] for f in result] == [flag]
    assert result[0]["source"] == "path"
    assert result[0]["matched"] == path
    assert result[0]["rule"]


def test_plain_source_files_return_empty():
    assert path_flags.flag_paths(spec("src/app.py", "src/util/helpers.ts", "README.md")) == []


def test_empty_spec_returns_empty():
    assert path_flags.flag_paths({}) == []
    assert path_flags.flag_paths({"files": []}) == []


def test_two_migration_files_yield_one_flag():
    result = path_flags.flag_paths(spec("app/migrations/0001_a.py", "app/migrations/0002_b.py"))
    assert len(result) == 1
    assert result[0]["name"] == "migration"
    assert result[0]["matched"] == "app/migrations/0001_a.py"
    assert result[0]["rule"] == "**/migrations/**"


def test_mixed_files_flag_each_family_once():
    result = path_flags.flag_paths(spec("src/a.py", "package.json", "web/package.json",
                                        ".github/workflows/ci.yml"))
    assert sorted(f["name"] for f in result) == ["ci-deploy", "dependency"]


def test_star_does_not_cross_directories():
    assert path_flags.flag_paths(spec("docs/Dockerfile/notes.md")) == []


def test_cli_reads_slice_file(tmp_path):
    slice_file = tmp_path / "slice.json"
    slice_file.write_text(json.dumps(spec("helm/values.yaml")))
    out = subprocess.run([sys.executable, str(SCRIPTS / "path_flags.py"), str(slice_file)],
                         capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [{"name": "infra", "source": "path",
                                "matched": "helm/values.yaml", "rule": "**/helm/**"}]


@pytest.mark.parametrize("path", ["deploy\\helm\\values.yaml", "./helm/Chart.yaml", "/helm/Chart.yaml"])
def test_paths_are_normalized_before_matching(path):
    assert [f["name"] for f in path_flags.flag_paths(spec(path))] == ["infra"]


def test_cli_reads_stdin():
    out = subprocess.run([sys.executable, str(SCRIPTS / "path_flags.py")], input=json.dumps(spec("helm/values.yaml")),
                         capture_output=True, text=True, check=True).stdout
    assert [f["name"] for f in json.loads(out)] == ["infra"]
