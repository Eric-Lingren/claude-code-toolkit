"""Shared by-path module loader for the learnings lane.

The lane directory is not a package, so siblings (and a few modules in other
script dirs) are loaded by file path under an explicit unique name. Two names
matter: review-watcher also has a top-level config.py, so callers pick the name.

The module is deliberately NOT registered in sys.modules: each caller gets its
own fresh module object, which is what the tests monkeypatch.

Bootstrap, since this file must itself be importable from a bare path. Each
lane module does, with HERE set to its own resolved directory:

    sys.path.insert(0, str(HERE))
    from lane_loader import load_module  # noqa: E402
    sys.path.remove(str(HERE))

The path entry is removed again so sibling names (config, kick, ...) do not
leak onto sys.path and shadow other directories' modules.
"""
import importlib.util


def load_module(name, path):
    """Execute the file at path as a fresh module called name and return it."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
