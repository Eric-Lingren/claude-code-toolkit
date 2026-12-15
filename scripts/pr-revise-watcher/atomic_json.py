"""One atomic JSON writer for the watcher's state files.

Writes through a uniquely named temp file in the destination directory, then os.replace, so a crash
leaves the old file intact. It takes no locks: callers keep whatever flock they hold around
load-modify-save.
"""
import contextlib
import json
import os
import tempfile


def write_json(path, data, *, prefix=".tmp-", sort_keys=False, trailing_newline=False, fsync=False):
    """Atomically replace `path` with `data` as JSON (indent=2). The directory must already exist."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=prefix, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=2, sort_keys=sort_keys)
            if trailing_newline:
                fh.write("\n")
            if fsync:
                fh.flush()
                os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
