#!/usr/bin/env python3
"""rewrite-evidence-paths.py — rewrite absolute home-directory paths in learning rows to the machine-independent form.

What: for every row in unified-learnings.jsonl, rewrites evidence[].ref and trace.seed /
trace.tasks with scripts/shared/evidence_paths.py (the same rule log-learning.py applies to
new rows): <home>/.dotfiles/<rest> -> <rest>, other <home>/<rest> -> ~/<rest>. Quotes and
every other field are left exactly as they are, and rows that need no change keep their
original line byte for byte.
When: to bring old rows into the same form as new ones, and again any time rows with absolute home
paths turn up (e.g. after a merge from another machine). Safe to repeat: a second run changes nothing.

Usage:
    rewrite-evidence-paths.py [--file PATH] [--apply] [--backup PATH | --no-backup]

    --file PATH     learnings file (default: claude-code-shared/learnings/unified-learnings.jsonl)
    --apply         write the changes. Without it nothing is written (dry run). The new content
                    goes to a temp file in the same directory, is fsynced, then replaces the log
                    with os.replace(), so a failure never leaves the log empty or partial.
    --backup PATH   with --apply, copy the original file to PATH first (default: <file>.bak)
    --no-backup     with --apply, skip the backup copy

Output (stdout): rows, rows_changed, refs_changed, and rows_still_citing_home_paths, the
rows that still contain "/Users/<name>/" or "/home/<name>/" in a quote or prose field
(left alone on purpose: quotes are verbatim excerpts).

Exit 0 on success (dry run or applied). Exit 1 on an unreadable file or bad arguments.
Lines that are not valid JSON are kept as they are and counted as skipped_lines.
"""

import argparse
import fcntl
import importlib.util
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
DEFAULT_FILE = SCRIPT_DIR.parents[1] / "learnings" / "unified-learnings.jsonl"
_HOME_IN_TEXT = re.compile(r"/(?:Users|home)/[^/\s\"']+/")


def _load_evidence_paths():
    spec = importlib.util.spec_from_file_location(
        "evidence_paths", SCRIPT_DIR.parent / "shared" / "evidence_paths.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def rewrite_lines(lines, ep):
    """Return (new_lines, stats). Unchanged and unparsable lines come back as given."""
    out = []
    stats = {"rows": 0, "rows_changed": 0, "refs_changed": 0,
             "rows_still_citing_home_paths": 0, "skipped_lines": 0}
    for line in lines:
        body = line.rstrip("\n")
        if not body.strip():
            out.append(line)
            continue
        try:
            row = json.loads(body)
        except ValueError:
            stats["skipped_lines"] += 1
            out.append(line)
            continue
        if not isinstance(row, dict):
            stats["skipped_lines"] += 1
            out.append(line)
            continue
        stats["rows"] += 1
        refs_changed = ep.normalize_row(row)
        if refs_changed:
            stats["rows_changed"] += 1
            stats["refs_changed"] += refs_changed
            out.append(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            body = out[-1]
        else:
            out.append(line)
        if _HOME_IN_TEXT.search(body):
            stats["rows_still_citing_home_paths"] += 1
    return out, stats


def _replace_atomically(path, content):
    """Write content to a temp file beside path, fsync it, then os.replace() it over path."""
    tmp_fd, tmp_path = tempfile.mkstemp(
        dir=path.parent, prefix=".rewrite-evidence-paths-tmp-", suffix=".jsonl")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as tmp_fh:
            tmp_fh.write(content)
            tmp_fh.flush()
            os.fsync(tmp_fh.fileno())
        shutil.copymode(path, tmp_path)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _open_locked(path):
    """Open path r+ holding LOCK_EX on the inode that path names once the lock is granted.

    Writers that os.replace() the log swap the inode while holding the lock, so a waiter can be
    granted the lock on an orphaned inode. Compare inodes after locking and reopen on a mismatch.
    """
    while True:
        fh = open(path, "r+", encoding="utf-8")
        try:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                current = os.stat(path)
            except FileNotFoundError:
                current = None
            held = os.fstat(fh.fileno())
            if current is not None and (current.st_ino, current.st_dev) == (held.st_ino, held.st_dev):
                return fh
        except BaseException:
            fh.close()
            raise
        fh.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--file", default=str(DEFAULT_FILE), help="learnings jsonl to rewrite")
    ap.add_argument("--apply", action="store_true", help="write the changes (default is a dry run)")
    ap.add_argument("--backup", help="with --apply, copy the original file here first (default: <file>.bak)")
    ap.add_argument("--no-backup", action="store_true", help="with --apply, do not copy the original file first")
    args = ap.parse_args(argv)
    if (args.backup or args.no_backup) and not args.apply:
        ap.error("--backup and --no-backup need --apply")
    if args.backup and args.no_backup:
        ap.error("--backup and --no-backup are mutually exclusive")

    path = pathlib.Path(args.file)
    ep = _load_evidence_paths()
    try:
        # Hold the writers' lock (log-learning.py appends under flock) from read to write.
        with _open_locked(path) as fh:
            try:
                lines = fh.read().splitlines(keepends=True)
                new_lines, stats = rewrite_lines(lines, ep)
                if args.apply and new_lines != lines:
                    if not args.no_backup:
                        shutil.copyfile(path, args.backup or f"{path}.bak")
                    _replace_atomically(path, "".join(new_lines))
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
    except OSError as error:
        print(f"ERROR: cannot rewrite {path}: {error}", file=sys.stderr)
        return 1

    mode = "applied" if args.apply else "dry-run (nothing written; pass --apply to write)"
    print(f"mode: {mode}")
    for key, val in stats.items():
        print(f"{key}: {val}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
