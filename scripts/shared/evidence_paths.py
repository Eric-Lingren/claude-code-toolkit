"""evidence_paths.py — machine-independent form for paths stored in learning rows.

What: normalize_path() turns an absolute home-directory path into a form that reads the
same on any machine; normalize_row() applies it to the path-valued fields of one learning
row (evidence[].ref, trace.seed, trace.tasks). Nothing else in a row is touched.
When: log-learning.py normalizes new rows before writing; rewrite-evidence-paths.py
normalizes rows already in unified-learnings.jsonl. Both share this one rule.

Convention (matches the repo-relative refs log-learning rows already carry, e.g.
docs/seeds/<file>.json):
    <home>/.dotfiles/<rest>   ->  <rest>         repo-relative, resolved from the dotfiles root
    <home>/<rest>             ->  ~/<rest>       check-anchors.py expands ~ when it reads a ref
    ~/.dotfiles/<rest>        ->  <rest>
    anything else (relative paths, URLs, /tmp, /private/tmp, ...) is returned unchanged
<home> is /Users/<name>, /home/<name>, or this process's own home directory. Dotfiles
worktrees (<home>/.dotfiles/.claude/worktrees/...) are not repo-relative, so they take the
~/ form. The function is idempotent.
"""

import os
import re

DOTFILES_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
_HOME_RE =re.compile(r"^(?:/Users/[^/]+|/home/[^/]+)(?=/|$)")
_DOTFILES_PREFIX = ".dotfiles/"
_WORKTREES_PREFIX = ".dotfiles/.claude/worktrees/"

# trace keys that hold file paths (task_id, pr, branch do not)
TRACE_PATH_KEYS = ("seed", "tasks")


def _under_home(path):
    """The part of an absolute path after the home directory ('' for home itself), or None."""
    home_match = _HOME_RE.match(path)
    if home_match:
        return path[home_match.end():].lstrip("/")
    home = os.path.expanduser("~")
    if home not in ("", "/", "~") and (path == home or path.startswith(home.rstrip("/") + "/")):
        return path[len(home):].lstrip("/")
    return None


def normalize_path(path):
    """Machine-independent form of one path string (non-strings and other paths pass through)."""
    if not isinstance(path, str):
        return path
    if path == "~":
        return path
    if path.startswith("~/"):
        rest = path[2:]
    else:
        rest = _under_home(path)
        if rest is None:
            return path
    if rest.startswith(_DOTFILES_PREFIX) and not rest.startswith(_WORKTREES_PREFIX):
        stripped = rest[len(_DOTFILES_PREFIX):]
        if stripped:
            return stripped
    return "~/" + rest if rest else "~"


def normalize_row(row):
    """Normalize the path-valued fields of a learning row in place; return how many changed."""
    changed = 0
    evidence = row.get("evidence")
    if isinstance(evidence, list):
        for item in evidence:
            if isinstance(item, dict) and isinstance(item.get("ref"), str):
                new = normalize_path(item["ref"])
                if new != item["ref"]:
                    item["ref"] = new
                    changed += 1
    trace = row.get("trace")
    if isinstance(trace, dict):
        for key in TRACE_PATH_KEYS:
            if isinstance(trace.get(key), str):
                new = normalize_path(trace[key])
                if new != trace[key]:
                    trace[key] = new
                    changed += 1
    return changed


def resolve_ref(ref):
    """Filesystem path to read for a stored ref.

    ~ expands to the home directory and absolute paths are used as given. A relative ref is
    read from the cwd when it exists there (refs into the repo being worked on), otherwise
    from the dotfiles root, which is where normalize_path() anchors repo-relative refs.
    """
    path = os.path.expanduser(ref)
    if os.path.isabs(path) or os.path.exists(path):
        return path
    rooted = os.path.join(DOTFILES_ROOT, path)
    return rooted if os.path.exists(rooted) else path
