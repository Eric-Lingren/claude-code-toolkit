#!/usr/bin/env python3
"""Load a repo's complexity-bot prompt and thresholds, or the dotfiles defaults.

Usage: bot_config.py --repo <path>

Reads <repo>/.github/complexity/prompt-*.md and parses score_pr.py with the
ast module (it is never imported or executed) for CUTS, PTS, THOROUGH_MODEL,
THOROUGH_SCORE, THOROUGH_CODE_LINES, NON_RUNTIME_PATTERNS and
NON_BLOCKING_FLAGS.

Prints JSON to stdout:
  {source: "repo"|"defaults", prompt_text, adapter_text, thresholds{...},
   warnings[]}

- No .github/complexity dir: defaults, silently (warnings is empty).
- Dir exists but a file or constant is missing or has an unexpected shape:
  one stderr line per problem starting "BOT LAYOUT CHANGED:", the same item
  recorded in warnings[], and the defaults are used. A value is never guessed:
  any problem sends the whole result to the defaults.

Defaults live in claude-code-shared/resources/slices/.
"""
import argparse
import ast
import json
import sys
from pathlib import Path

RESOURCES = Path(__file__).resolve().parents[2] / "resources" / "slices"
COMPLEXITY_DIR = Path(".github") / "complexity"
SCORER_FILE = "score_pr.py"
PREFIX = "BOT LAYOUT CHANGED:"
PTS_USED = 4
LABELLED_PTS = (1, 2, 3, 5)

CONSTANTS = (
    "CUTS",
    "PTS",
    "THOROUGH_MODEL",
    "THOROUGH_SCORE",
    "THOROUGH_CODE_LINES",
    "NON_RUNTIME_PATTERNS",
    "NON_BLOCKING_FLAGS",
)


class Missing(Exception):
    """A constant is absent or not statically readable."""


class BadShape(Exception):
    """A constant is present but not the expected shape."""


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str_seq(value):
    return isinstance(value, (list, tuple, set, frozenset)) and all(isinstance(item, str) for item in value)


def _check_cuts(value):
    if not isinstance(value, dict) or not value:
        return None
    out = {}
    for key, cut in value.items():
        if not isinstance(key, str) or not isinstance(cut, (tuple, list)):
            return None
        if len(cut) != 3 or not all(_is_int(bound) for bound in cut):
            return None
        out[key] = list(cut)
    return out


def _check_pts(value):
    # gate.py reads the first PTS_USED entries and labels each one.
    if (isinstance(value, (list, tuple)) and len(value) >= PTS_USED and all(_is_int(item) for item in value)
            and all(item in LABELLED_PTS for item in value[:PTS_USED])):
        return list(value)
    return None


def _check_str(value):
    return value if isinstance(value, str) and value else None


def _check_int(value):
    return value if _is_int(value) else None


def _check_patterns(value):
    if isinstance(value, (list, tuple)) and _is_str_seq(value):
        return list(value)
    return None


def _check_flags(value):
    if isinstance(value, (set, frozenset)) and _is_str_seq(value):
        return sorted(value)
    return None


VALIDATORS = {
    "CUTS": _check_cuts,
    "PTS": _check_pts,
    "THOROUGH_MODEL": _check_str,
    "THOROUGH_SCORE": _check_int,
    "THOROUGH_CODE_LINES": _check_int,
    "NON_RUNTIME_PATTERNS": _check_patterns,
    "NON_BLOCKING_FLAGS": _check_flags,
}

_CONTAINER_CALLS = {"frozenset": frozenset, "set": set, "tuple": tuple, "list": list}


def _static_value(node):
    """Evaluate a literal, or frozenset/set/tuple/list(<literal>), statically."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _CONTAINER_CALLS
        and len(node.args) == 1
        and not node.keywords
    ):
        return _CONTAINER_CALLS[node.func.id](ast.literal_eval(node.args[0]))
    return ast.literal_eval(node)


def parse_constants(source):
    """Return ({name: value}, {name: problem}) from score_pr.py source text.

    Only top-level assignments are read; the last one wins, as in Python.
    """
    tree = ast.parse(source)
    nodes = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                if isinstance(target, ast.Name) and target.id in CONSTANTS:
                    nodes[target.id] = stmt.value
        elif isinstance(stmt, ast.AnnAssign):
            if isinstance(stmt.target, ast.Name) and stmt.target.id in CONSTANTS and stmt.value is not None:
                nodes[stmt.target.id] = stmt.value
    values, problems = {}, {}
    for name in CONSTANTS:
        if name not in nodes:
            problems[name] = "constant %s not found in %s" % (name, SCORER_FILE)
            continue
        try:
            raw = _static_value(nodes[name])
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            problems[name] = "constant %s in %s is not a plain literal" % (name, SCORER_FILE)
            continue
        checked = VALIDATORS[name](raw)
        if checked is None:
            problems[name] = "constant %s in %s has an unexpected shape" % (name, SCORER_FILE)
            continue
        values[name] = checked
    return values, problems


def load_defaults():
    return {
        "prompt_text": (RESOURCES / "default-prompt.md").read_text(),
        "adapter_text": (RESOURCES / "scorer-adapter.md").read_text(),
        "thresholds": json.loads((RESOURCES / "default-thresholds.json").read_text()),
    }


def _is_repo_file(path, repo):
    """True when path resolves to a regular file under repo (no symlink escape)."""
    real = path.resolve()
    return real.is_file() and real.is_relative_to(repo.resolve())


def read_repo(complexity_dir):
    """Return (prompt_text, thresholds, warnings). Warnings non-empty means unusable."""
    warnings = []
    prompt_text = None
    prompts = sorted(complexity_dir.glob("prompt-*.md"))
    if not prompts:
        warnings.append("%s/prompt-*.md not found" % COMPLEXITY_DIR)
    elif len(prompts) > 1:
        names = ", ".join(prompt.name for prompt in prompts)
        warnings.append("%s/prompt-*.md matches more than one file (%s)" % (COMPLEXITY_DIR, names))
    elif not _is_repo_file(prompts[0], complexity_dir.parent.parent):
        warnings.append("%s is not a regular file inside the repo" % prompts[0].name)
    else:
        try:
            prompt_text = prompts[0].read_text()
        except (OSError, UnicodeDecodeError) as exc:
            warnings.append("%s unreadable (%s)" % (prompts[0].name, exc.__class__.__name__))

    thresholds = None
    scorer = complexity_dir / SCORER_FILE
    if not scorer.is_file():
        warnings.append("%s/%s not found" % (COMPLEXITY_DIR, SCORER_FILE))
    else:
        try:
            values, problems = parse_constants(scorer.read_text())
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as exc:
            warnings.append("%s could not be parsed (%s)" % (SCORER_FILE, exc.__class__.__name__))
        else:
            warnings.extend(problems[name] for name in CONSTANTS if name in problems)
            if not problems:
                thresholds = values
    return prompt_text, thresholds, warnings


def build(repo):
    defaults = load_defaults()
    complexity_dir = Path(repo) / COMPLEXITY_DIR
    if not complexity_dir.is_dir():
        return {"source": "defaults", **defaults, "warnings": []}
    prompt_text, thresholds, warnings = read_repo(complexity_dir)
    if warnings:
        return {"source": "defaults", **defaults, "warnings": warnings}
    return {
        "source": "repo",
        "prompt_text": prompt_text,
        "adapter_text": defaults["adapter_text"],
        "thresholds": thresholds,
        "warnings": [],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--repo", required=True, help="path to the target repo root")
    args = parser.parse_args(argv)
    if not Path(args.repo).is_dir():
        print("bot_config.py: --repo %s is not a directory" % args.repo, file=sys.stderr)
        return 2
    result = build(args.repo)
    for warning in result["warnings"]:
        print("%s %s" % (PREFIX, warning), file=sys.stderr)
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
