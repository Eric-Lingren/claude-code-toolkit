"""Tests for scripts/attribution/branch-to-seed.py and the tracer spawn wiring in its callers."""

import json
import os
import pathlib
import subprocess
import sys

import pytest

SHARED = pathlib.Path(__file__).resolve().parents[3] / "claude-code-shared"
SCRIPT = SHARED / "scripts" / "attribution" / "branch-to-seed.py"


def _tasks(name, root, *, source, branching, task_branches=(None,)):
    path = root / "docs" / "tasks" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "source": source,
        "branching": branching,
        "tasks": [{"id": f"T-{index}", "branch": branch} for index, branch in enumerate(task_branches)],
    }))
    return path


def _seed(name, root):
    path = root / "docs" / "seeds" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    return path


def run(root, *args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args, "--root", str(root)],
        capture_output=True, text=True,
    )


@pytest.fixture
def repo(tmp_path):
    _seed("20261104-0114-phase-2.json", tmp_path)
    _tasks("20261104-0117-phase-2.json", tmp_path,
           source={"type": "seed", "ref": "20261104-0114-phase-2.json"},
           branching={"strategy": "single", "branch": "feat/phase-2"})
    return tmp_path


class TestLookup:
    def test_branch_with_seed_returns_seed_and_tasks_paths(self, repo):
        result = run(repo, "feat/phase-2")
        assert result.returncode == 0, result.stderr
        out = json.loads(result.stdout)
        assert out["seed_path"] == "docs/seeds/20261104-0114-phase-2.json"
        assert out["tasks_path"] == "docs/tasks/20261104-0117-phase-2.json"

    def test_branch_with_no_seed_exits_nonzero_with_clear_message(self, repo):
        result = run(repo, "feat/unknown")
        assert result.returncode == 1
        assert result.stdout.strip() == ""
        assert "no seed found for branch 'feat/unknown'" in result.stderr

    def test_session_sourced_tasks_file_has_no_seed(self, tmp_path):
        _tasks("20261116-2112-pr-review.json", tmp_path,
               source={"type": "session", "ref": None},
               branching={"strategy": "per-task"}, task_branches=("fix/x",))
        result = run(tmp_path, "fix/x")
        assert result.returncode == 1
        assert "no seed found" in result.stderr

    def test_per_task_branch_matches_task_branch(self, tmp_path):
        _seed("20260101-0000-s.json", tmp_path)
        _tasks("20260101-0001-s.json", tmp_path,
               source={"type": "seed", "ref": "20260101-0000-s.json"},
               branching={"strategy": "per-task"}, task_branches=("feat/a", "feat/b"))
        out = json.loads(run(tmp_path, "feat/b").stdout)
        assert out["seed_path"] == "docs/seeds/20260101-0000-s.json"

    def test_newest_tasks_file_wins_when_branch_is_shared(self, tmp_path):
        for stamp in ("20261103-1938", "20261103-2230"):
            _seed(f"{stamp}-seed.json", tmp_path)
            _tasks(f"{stamp}-tasks.json", tmp_path,
                   source={"type": "seed", "ref": f"{stamp}-seed.json"},
                   branching={"strategy": "single", "branch": "feat/shared"})
        out = json.loads(run(tmp_path, "feat/shared").stdout)
        assert out["tasks_path"] == "docs/tasks/20261103-2230-tasks.json"
        assert out["seed_path"] == "docs/seeds/20261103-2230-seed.json"

    def test_remote_prefix_on_branch_is_ignored(self, repo):
        assert run(repo, "origin/feat/phase-2").returncode == 0
        assert run(repo, "refs/heads/feat/phase-2").returncode == 0

    def test_archived_tasks_file_still_resolves(self, tmp_path):
        archive = tmp_path / "docs" / "archive"
        archive.mkdir(parents=True)
        (archive / "bundle.json").write_text(json.dumps({
            "condensed_from": ["20260101-0001-s.json", "20260101-0000-s.json"],
            "artifacts": [{
                "filename": "20260101-0001-s.json",
                "content": {
                    "source": {"type": "seed", "ref": "20260101-0000-s.json"},
                    "branching": {"strategy": "single", "branch": "feat/old"},
                    "tasks": [],
                },
            }],
        }))
        out = json.loads(run(tmp_path, "feat/old").stdout)
        assert out["seed_path"] == "docs/seeds/20260101-0000-s.json"
        assert out["tasks_path"] == "docs/tasks/20260101-0001-s.json"

    def test_malformed_tasks_file_is_skipped(self, repo):
        (repo / "docs" / "tasks" / "bad.json").write_text("{not json")
        assert run(repo, "feat/phase-2").returncode == 0


class TestPathSafety:
    """Seed ref and tasks file name must be bare *.json file names, never paths."""

    @pytest.mark.parametrize("ref", [
        "../../x.json", "../x.json", "sub/x.json", "/etc/x.json", "..json/x", "x.txt",
        "x", "..", ".json/..", "x.json\n", "x y.json", "",
    ])
    def test_unsafe_seed_ref_is_rejected(self, tmp_path, ref):
        _tasks("20261104-0117-p.json", tmp_path,
               source={"type": "seed", "ref": ref},
               branching={"strategy": "single", "branch": "feat/p"})
        result = run(tmp_path, "feat/p")
        assert result.returncode == 1
        assert result.stdout.strip() == ""

    def test_unsafe_ref_does_not_shadow_safe_older_match(self, tmp_path):
        _tasks("20261104-0100-p.json", tmp_path,
               source={"type": "seed", "ref": "20261104-0050-p.json"},
               branching={"strategy": "single", "branch": "feat/p"})
        _tasks("20261104-0200-p.json", tmp_path,
               source={"type": "seed", "ref": "../../x.json"},
               branching={"strategy": "single", "branch": "feat/p"})
        out = json.loads(run(tmp_path, "feat/p").stdout)
        assert out["seed_path"] == "docs/seeds/20261104-0050-p.json"
        assert out["tasks_path"] == "docs/tasks/20261104-0100-p.json"

    @pytest.mark.parametrize("filename", ["../../evil.json", "a/b.json", "", "evil.txt"])
    def test_unsafe_archived_filename_is_rejected(self, tmp_path, filename):
        archive = tmp_path / "docs" / "archive"
        archive.mkdir(parents=True)
        (archive / "bundle.json").write_text(json.dumps({
            "artifacts": [{
                "filename": filename,
                "content": {
                    "source": {"type": "seed", "ref": "20260101-0000-s.json"},
                    "branching": {"strategy": "single", "branch": "feat/old"},
                    "tasks": [],
                },
            }],
        }))
        result = run(tmp_path, "feat/old")
        assert result.returncode == 1
        assert result.stdout.strip() == ""

    def test_safe_dotted_names_are_accepted(self, tmp_path):
        _tasks("20261104-0117-a.b_c-d.json", tmp_path,
               source={"type": "seed", "ref": "20261104-0114-a.b_c-d.json"},
               branching={"strategy": "single", "branch": "feat/p"})
        assert run(tmp_path, "feat/p").returncode == 0


class TestArgumentHandling:
    def test_missing_branch_is_usage_error(self, repo):
        result = subprocess.run([sys.executable, str(SCRIPT), "--root", str(repo)],
                           capture_output=True, text=True)
        assert result.returncode == 2
        assert "usage" in result.stderr.lower()

    def test_help_exits_zero(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--help"], capture_output=True, text=True)
        assert result.returncode == 0
        assert "branch" in result.stdout.lower()

    def test_empty_branch_is_usage_error(self, repo):
        assert run(repo, "").returncode == 2


class TestDefaultRoot:
    """Without --root the script resolves the git toplevel, else the cwd."""

    @staticmethod
    def _env(ceiling):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env["GIT_CEILING_DIRECTORIES"] = str(ceiling)
        return env

    def _run_no_root(self, cwd, branch, ceiling):
        return subprocess.run(
            [sys.executable, str(SCRIPT), branch],
            capture_output=True, text=True, cwd=str(cwd), env=self._env(ceiling),
        )

    @staticmethod
    def _fixture_docs(root):
        _seed("20261104-0114-phase-2.json", root)
        _tasks("20261104-0117-phase-2.json", root,
               source={"type": "seed", "ref": "20261104-0114-phase-2.json"},
               branching={"strategy": "single", "branch": "feat/phase-2"})

    def test_inside_git_repo_uses_toplevel_not_cwd(self, tmp_path):
        top = tmp_path / "work"
        sub = top / "pkg" / "nested"
        sub.mkdir(parents=True)
        subprocess.run(["git", "init", "-q"], cwd=str(top), env=self._env(tmp_path), check=True)
        self._fixture_docs(top)
        result = self._run_no_root(sub, "feat/phase-2", tmp_path)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["tasks_path"] == "docs/tasks/20261104-0117-phase-2.json"

    def test_outside_git_repo_falls_back_to_cwd(self, tmp_path):
        cwd = tmp_path / "plain"
        cwd.mkdir()
        self._fixture_docs(cwd)
        result = self._run_no_root(cwd, "feat/phase-2", tmp_path)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["seed_path"] == "docs/seeds/20261104-0114-phase-2.json"

    def test_outside_git_repo_without_docs_reports_no_seed(self, tmp_path):
        cwd = tmp_path / "empty"
        cwd.mkdir()
        result = self._run_no_root(cwd, "feat/phase-2", tmp_path)
        assert result.returncode == 1
        assert "no seed found" in result.stderr


# --- tracer spawn wiring -----------------------------------------------------------------------

CAPTURE = SHARED / "resources" / "attribution-capture.md"
PR_REVISE = SHARED / "skills" / "pr-revise" / "SKILL.md"
PR_CODE_REVIEW = SHARED / "skills" / "pr-code-review" / "SKILL.md"
LOOKUP = "scripts/attribution/branch-to-seed.py"


def _tracer_inputs(text, anchor):
    """The bullet inputs listed for the tracer spawn that follows `anchor`."""
    tail = text[text.index(anchor):]
    spawn = tail[tail.index("attribution-tracer"):]
    lines = []
    started = False
    for line in spawn.splitlines():
        if line.lstrip().startswith("- `"):
            started = True
            lines.append(line)
        elif started and not line.startswith(" "):
            break
    return "\n".join(lines)


class TestPrCodeReviewSpawn:
    @pytest.fixture(scope="class")
    def inputs(self):
        return _tracer_inputs(CAPTURE.read_text(), "Spawn the `attribution-tracer`")

    def test_skill_still_points_at_capture_resource(self):
        text = PR_CODE_REVIEW.read_text()
        block = text[text.index("<!-- attribution-capture:start -->"):text.index("<!-- attribution-capture:end -->")]
        assert "resources/attribution-capture.md" in block

    def test_spawn_passes_seed_path(self, inputs):
        assert "`seed_path`" in inputs

    def test_spawn_passes_tasks_path(self, inputs):
        assert "`tasks_path`" in inputs

    def test_seed_and_tasks_are_not_left_to_session_memory(self):
        text = CAPTURE.read_text()
        assert LOOKUP in text
        assert "referenced in this session" not in text

    def test_lookup_runs_before_spawn(self):
        text = CAPTURE.read_text()
        assert text.index("branch-to-seed.py") < text.index("Spawn the `attribution-tracer`")


class TestPrReviseSpawn:
    @pytest.fixture(scope="class")
    def inputs(self):
        return _tracer_inputs(PR_REVISE.read_text(), "## Step 8")

    def test_spawn_passes_seed_path(self, inputs):
        assert "`seed_path`" in inputs

    def test_spawn_passes_tasks_path(self, inputs):
        assert "`tasks_path`" in inputs

    def test_spawn_keeps_existing_inputs(self, inputs):
        for field in ("issue_description", "pr_url", "branch", "transcript_path"):
            assert f"`{field}`" in inputs

    def test_lookup_runs_before_spawn(self):
        step8 = PR_REVISE.read_text()
        step8 = step8[step8.index("## Step 8"):]
        assert step8.index("branch-to-seed.py") < step8.index("`attribution-tracer` subagent")

    def test_no_seed_is_not_a_blocker(self):
        step8 = PR_REVISE.read_text()
        step8 = step8[step8.index("## Step 8"):step8.index("### 8b")]
        assert "omit" in step8.lower()


class TestGuardCatchesDroppedFields:
    """The input extractor must see a dropped field, so the wiring tests cannot pass vacuously."""

    def test_extractor_reports_missing_field(self):
        text = "## Step 8\nspawn `attribution-tracer` subagent with:\n- `issue_description`: x\n- `pr_url`: y\n"
        inputs = _tracer_inputs(text, "## Step 8")
        assert "`seed_path`" not in inputs
        assert "`tasks_path`" not in inputs
        assert "`issue_description`" in inputs
