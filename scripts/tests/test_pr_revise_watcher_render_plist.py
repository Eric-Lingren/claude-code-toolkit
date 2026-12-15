"""render-plist.py carries the optional env vars and XML-escapes them. Renders to stdout only."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "pr-revise-watcher" / "render-plist.py"


def _render(extra_env, tmp):
    env = {k: v for k, v in os.environ.items()
           if k not in ("PR_REVISE_WATCHER_HOME", "PR_REVISE_WATCHER_POLICY")}
    env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(SCRIPT), "local.test", "/tmp/w.sh", "5", str(tmp)],
        env=env, capture_output=True, text=True, check=True).stdout


def test_carried_env_is_escaped_in_output():
    with tempfile.TemporaryDirectory() as tmp:
        out = _render({"PR_REVISE_WATCHER_HOME": "/a & b/<home>",
                       "PR_REVISE_WATCHER_POLICY": "/p/policy&x.json"}, tmp)
    assert "<key>PR_REVISE_WATCHER_HOME</key>" in out
    assert "<string>/a &amp; b/&lt;home&gt;</string>" in out
    assert "<key>PR_REVISE_WATCHER_POLICY</key>" in out
    assert "<string>/p/policy&amp;x.json</string>" in out
    assert "/a & b" not in out


def test_unset_carried_env_is_omitted():
    with tempfile.TemporaryDirectory() as tmp:
        out = _render({}, tmp)
    assert "PR_REVISE_WATCHER_HOME" not in out
    assert "PR_REVISE_WATCHER_POLICY" not in out


def test_rendered_interval_is_the_two_minute_check_interval():
    sys.path.insert(0, str(SCRIPT.parent))
    import config
    with tempfile.TemporaryDirectory() as tmp:
        out = subprocess.run(
            [sys.executable, str(SCRIPT), "local.test", "/tmp/w.sh",
             str(config.CHECK_INTERVAL_MINUTES), tmp],
            capture_output=True, text=True, check=True).stdout
    assert "<key>StartInterval</key>\n  <integer>120</integer>" in out
