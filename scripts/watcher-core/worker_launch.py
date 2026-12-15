#!/usr/bin/env python3
"""Start a detached worker for one request and record it for supervision.

start_worker(argv, cwd, rdir) runs argv from cwd with no stdin, stdout and stderr
appended to <rdir>/runner.log, as its own session leader (so a killed launcher or a
timeout kill reaches the whole process group), then writes <rdir>/run.json with its
pid. The shell side of a worker (headless claude, events, banners) is worker-lib.sh.
"""
import os
import subprocess

from run_supervision import write_run


def start_worker(argv, cwd, rdir, env=None):
    """Launch argv detached in cwd (with env, default the caller's); returns the process."""
    with open(os.path.join(rdir, "runner.log"), "ab") as out:
        proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out,
                                stderr=out, start_new_session=True, env=env)
    write_run(rdir, proc.pid)
    return proc
