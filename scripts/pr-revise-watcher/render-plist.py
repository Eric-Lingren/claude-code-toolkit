#!/usr/bin/env python3
"""Render local.pr-revise-watcher.plist.template to stdout.

Usage: render-plist.py LABEL WATCHER_SH INTERVAL_MINUTES STATE_DIR
Every path is absolute because launchd does not load the shell PATH.
PR_REVISE_WATCHER_HOME and PR_REVISE_WATCHER_POLICY, when set, are carried into the job
environment.
"""
import os
import sys
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
CARRIED = ("PR_REVISE_WATCHER_HOME", "PR_REVISE_WATCHER_POLICY")


def main(argv):
    label, watcher, minutes, state_dir = argv
    home = os.path.expanduser("~")
    path = ":".join(["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin",
                     "/usr/sbin", "/sbin", os.path.join(home, ".local/bin")])
    extra = "\n".join("    <key>%s</key>\n    <string>%s</string>" % (k, escape(os.environ[k]))
                      for k in CARRIED if os.environ.get(k))
    subs = {
        "LABEL": label, "WATCHER_SH": watcher, "HOME": home, "PATH": path,
        "EXTRA_ENV": extra, "INTERVAL_SECONDS": str(int(minutes) * 60),
        "OUT_LOG": os.path.join(state_dir, "launchd.out.log"),
        "ERR_LOG": os.path.join(state_dir, "launchd.err.log"),
    }
    with open(os.path.join(HERE, "local.pr-revise-watcher.plist.template")) as fh:
        text = fh.read()
    for k, v in subs.items():
        text = text.replace("@%s@" % k, v if k == "EXTRA_ENV" else escape(v))
    sys.stdout.write(text)


if __name__ == "__main__":
    main(sys.argv[1:])
