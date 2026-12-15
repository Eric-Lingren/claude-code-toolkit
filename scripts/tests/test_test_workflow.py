"""Guard: the CI test workflow triggers on every pull_request and runs run-all-tests.sh.

Text-based on purpose: PyYAML is not a dependency of the suite.
"""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
WORKFLOW = REPO / ".github" / "workflows" / "test.yml"


def _text():
    return WORKFLOW.read_text()


def _top_level_block(name):
    """Return the indented lines under a top-level `name:` key."""
    lines = _text().splitlines()
    out, inside = [], False
    for line in lines:
        if re.match(rf"^{re.escape(name)}:", line):
            inside = True
            rest = line.split(":", 1)[1].strip()
            if rest:
                out.append(rest)
            continue
        if inside:
            if line and not line[0].isspace() and not line.startswith("#"):
                break
            out.append(line)
    return "\n".join(out)


def test_workflow_file_exists():
    assert WORKFLOW.is_file()


def test_triggers_on_pull_request():
    assert re.search(r"^\s+pull_request:", _top_level_block("on"), re.M)


def test_pull_request_trigger_has_no_filters():
    block = _top_level_block("on")
    pr = block.split("pull_request:", 1)[1]
    for key in ("paths", "paths-ignore", "branches", "branches-ignore"):
        assert not re.search(rf"^\s+{key}:", pr, re.M), f"pull_request has {key} filter"


def test_invokes_run_all_tests():
    assert re.search(r"^\s+run:\s*(bash\s+)?\.?/?run-all-tests\.sh\s*$", _text(), re.M)


def test_permissions_read_only():
    assert re.search(r"^permissions:\s*\n\s+contents:\s*read\s*$", _text(), re.M)


def test_concurrency_cancels_superseded_runs():
    block = _top_level_block("concurrency")
    assert "group:" in block
    assert re.search(r"cancel-in-progress:\s*true", block)


def test_actions_are_pinned_to_a_commit_sha():
    uses = re.findall(r"^\s+uses:\s*(\S+)", _text(), re.M)
    assert uses
    for use in uses:
        # A local action lives in this repo, so the checkout pins it.
        assert use.startswith("./") or re.search(r"@[0-9a-f]{40}$", use), f"{use} is not pinned to a commit SHA"


def _steps_using(action_prefix):
    """Return the text of every step whose `uses:` starts with action_prefix."""
    chunks = re.split(r"^\s+- name:", _text(), flags=re.M)[1:]
    return [chunk for chunk in chunks if re.search(rf"^\s+uses:\s*{re.escape(action_prefix)}", chunk, re.M)]


def test_every_checkout_drops_persisted_credentials():
    steps = _steps_using("actions/checkout@")
    assert len(steps) >= 3, "expected checkout steps in the test, compare and smoke jobs"
    for step in steps:
        assert re.search(r"^\s+persist-credentials:\s*false\s*$", step, re.M), step.splitlines()[0]


def _run_scripts():
    """Yield the body of every `run:` step value (inline or block scalar)."""
    lines = _text().splitlines()
    index = 0
    while index < len(lines):
        match = re.match(r"^(\s+)run:\s*(.*)$", lines[index])
        if not match:
            index += 1
            continue
        indent, rest = len(match.group(1)), match.group(2)
        if rest.startswith(("|", ">")):
            body = []
            index += 1
            while index < len(lines) and (not lines[index].strip() or len(lines[index]) - len(lines[index].lstrip()) > indent):
                body.append(lines[index])
                index += 1
            yield "\n".join(body)
        else:
            yield rest
            index += 1


def test_no_expression_expanded_into_run_scripts():
    scripts = list(_run_scripts())
    assert scripts
    for script in scripts:
        assert "${{" not in script, f"expression expanded into a run script, pass it through env: {script!r}"


def test_comment_job_runs_trusted_base_code():
    """The compare job holds a write token: it must check out the base SHA, not the PR merge ref."""
    compare = re.search(r"^  compare:\n(.*?)(?=^  \w[\w-]*:\n|\Z)", _text(), re.M | re.S).group(1)
    assert re.search(r"ref:\s*\$\{\{\s*github\.event\.pull_request\.base\.sha\s*\}\}", compare)
    assert "pull-requests: write" in compare


def test_pytest_is_pinned():
    assert re.search(r"pytest==\d+\.\d+", _text())
