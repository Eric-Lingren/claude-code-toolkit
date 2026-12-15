"""check-anchors.py: repo-relative refs resolve from the dotfiles root when absent from the cwd."""

import json
import pathlib
import subprocess
import sys

DOTFILES = pathlib.Path(__file__).resolve().parents[3]
SCRIPT = DOTFILES / "claude-code-shared" / "scripts" / "learning" / "check-anchors.py"
SEED = ".claude/CLAUDE.md"


def _run(entry, cwd):
    record = json.dumps({"evidence": [entry]})
    out = subprocess.run([sys.executable, str(SCRIPT)], input=record, capture_output=True,
                         text=True, cwd=str(cwd))
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.splitlines()[0])


def test_relative_ref_resolves_from_dotfiles_root_when_cwd_is_elsewhere(tmp_path):
    word = (DOTFILES / SEED).read_text().split()[1]
    res = _run({"source": "artifact", "ref": SEED, "quote": word}, tmp_path)
    assert res["status"] == "MATCH"


def test_relative_ref_prefers_cwd_file(tmp_path):
    (tmp_path / SEED).parent.mkdir(parents=True)
    (tmp_path / SEED).write_text("local only text")
    res = _run({"source": "artifact", "ref": SEED, "quote": "local only text"}, tmp_path)
    assert res["status"] == "MATCH"


def test_relative_ref_missing_everywhere_is_missing(tmp_path):
    res = _run({"source": "artifact", "ref": "docs/seeds/does-not-exist.json", "quote": "x"}, tmp_path)
    assert res["status"] == "MISSING"


def test_tilde_ref_still_expands(tmp_path):
    res = _run({"source": "artifact", "ref": "~/.dotfiles-nonexistent-xyz/a.md", "quote": "x"}, tmp_path)
    assert res["status"] == "MISSING"
