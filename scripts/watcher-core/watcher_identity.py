#!/usr/bin/env python3
"""Identity of one watcher: the four values that tell the shared core which watcher it serves.

  name            "my-watcher": names the state directory and derives the env prefix
  label           launchd job label ("local.my-watcher")
  worker_env_flag env var exported as 1 inside the headless worker ("MY_WORKER"),
                  so tools can refuse to write when a worker is running them
  state_dir       where the log, state file, run folders and dedup files live; defaults to
                  ~/.local/state/<name>

Every override a watcher exposes for tests is spelled <ENV_PREFIX>_<SUFFIX>, where the
prefix is the name upper-cased with dashes as underscores (my-watcher ->
MY_WATCHER). env("HOME") is the state directory override, env("LABEL") the label's.

The core never names a concrete watcher: every module takes an identity (or values
derived from one) from its caller.
"""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class WatcherIdentity:
    name: str
    label: str
    worker_env_flag: str
    state_dir_default: str = ""

    @property
    def env_prefix(self):
        return self.name.upper().replace("-", "_")

    def env_var(self, suffix):
        return f"{self.env_prefix}_{suffix}"

    def env(self, suffix, default=None):
        """Value of <PREFIX>_<SUFFIX>, or default when unset or empty."""
        return os.environ.get(self.env_var(suffix)) or default

    def state_dir(self):
        return self.env("HOME") or os.path.expanduser(
            self.state_dir_default or f"~/.local/state/{self.name}")

    def resolved_label(self):
        return self.env("LABEL", self.label)
