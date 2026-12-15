"""Boundary of the learnings-lane unwind: a kept module must not import, load by path, or run a removed module.

"Removed" is the set of lane files that no longer exist (REMOVED below). A kept module that names one would break at
import or run time. The scan is by AST, so prose in docstrings and comments is ignored; what counts is an import
statement or any string constant that is a path ending in a removed file's name (which covers load_module, importlib
and subprocess arguments). EXCEPTIONS is the explicit allow-list: {(kept file, removed name): reason}; it must stay
minimal and empty is the goal.

How this differs from test_no_stale_lane_refs.py: that test greps every tracked text file (skills, agents, docs,
settings) for removed names as plain text. This one checks only the KEPT code modules, and only for real code
references (imports and path-like string constants), so it can tell a live dependency from a mention in prose."""
import ast
import re
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
LANE = SCRIPTS / "learnings-lane"

KEPT = [
    LANE / file_name for file_name in (
        "validator_stage.py", "interactive_run.py", "requirement_split.py", "requirement_drafter.py", "drop_audit.py",
        "lane_writeback.py", "lane_close_no_penalty.py", "ledger_checks.py", "lane_benchmark.py",
        "lane_status.py", "tick_record.py", "lane_cost.py", "exit_bar.py", "config.py", "lane_loader.py",
        "procgroup.py", "requirement_verdicts.py")
] + [SCRIPTS / "learning" / "learnings-push.py"]

# Stem (or the full file name when it is not a .py) of every file removed from the lane dir.
REMOVED = {
    "lane_selfcheck", "lane_invariants", "reconcile",
    "lane.sh", "run-tick.sh", "local.learnings-lane.plist.template", "render-plist", "lane_lock", "safety_check",
    "lane_notify", "lane_failure_capture", "lane_attempts",
    "lane_select", "pregroup", "cluster_target", "cluster_flags", "validate_clusters", "cluster-contract.json",
    "lesson_groups", "cross_cluster", "learnings-clusterer",
    "requirement_ledger", "requirement_verifier", "verifier_prompt.md", "verify_comment_quotes",
    "gate_runner", "lane_gate", "finding_mapper", "replay_review",
    "kick", "headless_run", "pr_opener", "validate_run_file", "run-file-contract.json", "lane-cfg.sh",
    "migration_audit", "regression_check", "verdict_apply",
}
EXCEPTIONS = {}

_SUFFIX = r"(?:\.py|\.sh|\.json|\.md|\.template)?"


def _removed_name_in(text):
    """The removed name a path-like string points at, else None. Only a whole path counts (no spaces)."""
    if not text or re.search(r"\s", text):
        return None
    base = text.replace("\\", "/").rsplit("/", 1)[-1]
    for name in REMOVED:
        if base == name or (not Path(name).suffix and re.fullmatch(re.escape(name) + _SUFFIX, base)):
            return name
    return None


def _docstring_nodes(tree):
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                out.add(id(body[0].value))
    return out


def removed_refs(path):
    """Removed names a source file reaches: via an import, or via a path-like string constant outside docstrings."""
    tree = ast.parse(Path(path).read_text())
    docs = _docstring_nodes(tree)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [node.module or ""] + [alias.name for alias in node.names]
        else:
            mods = []
        for module_name in mods:
            hit = _removed_name_in(module_name.split(".")[0])
            if hit:
                found.add(hit)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            hit = _removed_name_in(node.value)
            if hit:
                found.add(hit)
    return found


def test_every_kept_file_exists():
    assert [kept_path for kept_path in KEPT if not kept_path.is_file()] == []


def test_no_kept_module_reaches_a_removed_module():
    bad = {}
    for kept_path in KEPT:
        refs = {removed_ref for removed_ref in removed_refs(kept_path) if (kept_path.name, removed_ref) not in EXCEPTIONS}
        if refs:
            bad[kept_path.name] = sorted(refs)
    assert bad == {}


def test_the_allow_list_is_not_stale():
    for (name, removed), reason in EXCEPTIONS.items():
        assert reason
        assert removed in removed_refs(LANE / name), f"{name} no longer names {removed}: drop the exception"


# --- the scanner itself: it must catch each way a kept module could reach a removed one ----------------------------

def _scan(tmp_path, src):
    file_path = tmp_path / "m.py"
    file_path.write_text(src)
    return removed_refs(file_path)


def test_scanner_catches_a_by_path_load(tmp_path):
    assert _scan(tmp_path, 'x = load_module("n", HERE / "lane_invariants.py")\n') == {"lane_invariants"}


def test_scanner_catches_a_plain_import(tmp_path):
    assert _scan(tmp_path, "import kick\nfrom replay_review import strip_claude_config\n") == {"kick", "replay_review"}


def test_scanner_catches_a_subprocess_script_path(tmp_path):
    assert _scan(tmp_path, 'subprocess.run(["bash", str(HERE / "lane.sh"), "status"])\n') == {"lane.sh"}
    assert _scan(tmp_path, 'p = "claude-code-shared/agents/learning/learnings-clusterer.md"\n') == {"learnings-clusterer"}


def test_scanner_ignores_prose_in_docstrings_and_comments(tmp_path):
    src = '"""Used by kick.py and lane_select.py."""\n# lane_gate.py\nx = "kick holds the lock"\ny = "kick.lock"\n'
    assert _scan(tmp_path, src) == set()


def test_scanner_does_not_flag_the_kept_neighbours(tmp_path):
    src = 'a = load_module("c", HERE / "config.py")\nb = HERE.parent / "learning" / "learnings-push.py"\n'
    assert _scan(tmp_path, src) == set()
