"""Load review-watcher modules without colliding with pr-revise-watcher modules.

Both watcher dirs have bare-named modules (alerts, config, watcher, ...) that import each
other by bare name. In one pytest process the first importer wins in sys.modules, so a
second bare import silently returns the other watcher's module. This helper imports the
review-watcher modules fresh while the conflicting sys.modules entries are swapped out,
then restores them, so tests for either watcher still see their own modules.
"""
import contextlib
import importlib
import pathlib
import sys

WATCHER_DIR = pathlib.Path(__file__).resolve().parents[1] / "review-watcher"
_STEMS = {p.stem for p in WATCHER_DIR.glob("*.py") if p.stem.isidentifier()}


@contextlib.contextmanager
def review_watcher_modules(*names):
    """Yield a tuple of freshly imported review-watcher modules, one per name.

    Modules are re-imported on every entry, so env read at import time
    (REVIEW_WATCHER_HOME) is picked up. sys.modules and sys.path are restored on exit.
    """
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k in _STEMS}
    saved_path = list(sys.path)
    sys.path.insert(0, str(WATCHER_DIR))
    try:
        yield tuple(importlib.import_module(n) for n in names)
    finally:
        for k in [k for k in sys.modules if k in _STEMS]:
            del sys.modules[k]
        sys.modules.update(saved)
        sys.path[:] = saved_path


def load_review_watcher_modules(*names):
    """Import once and keep the module objects; sys.modules is left as it was."""
    with review_watcher_modules(*names) as mods:
        return mods
