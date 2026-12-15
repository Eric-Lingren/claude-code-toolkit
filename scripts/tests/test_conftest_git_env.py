"""Guard: tests that build tmp git repos must not inherit the outer repo's GIT_* variables.

Self-contained: runs a throwaway test file next to a copy of conftest.py, so it does not depend on any other
test in the suite."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent

PROBE = '''
import os
import subprocess

def test_poisoned_git_env_is_cleared_and_tmp_repo_works(tmp_path):
    for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"):
        assert name not in os.environ, name
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert (tmp_path / ".git").is_dir()
'''


def test_git_repo_env_does_not_leak_into_tests(tmp_path):
    shutil.copy(TESTS / "conftest.py", tmp_path / "conftest.py")
    (tmp_path / "test_probe.py").write_text(PROBE)
    env = dict(os.environ, GIT_INDEX_FILE="/nonexistent/index", GIT_DIR="/nonexistent/gitdir",
               GIT_WORK_TREE="/nonexistent/tree")
    p = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path / "test_probe.py")],
        capture_output=True, text=True, env=env, cwd=tmp_path)
    assert p.returncode == 0, p.stdout + p.stderr
