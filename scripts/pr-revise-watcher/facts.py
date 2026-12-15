#!/usr/bin/env python3
"""Facts: exact, model-free facts about each PR comment, for the rules script.

What: reads collect.py output and scope_context.py output (JSON files) plus the user's GitHub
login, and prints a fact record (contracts/pr-revise-fact-record-schema.json):
  {"pr", "user_login", "facts": [{id, kind, author_login, is_user, is_bot, bot_name, path,
   on_changed_line, touches_blocked_path, blocked_path_kind}]}
User identity comes only from the GitHub author field, never from comment text. Tri-state
facts are true / false / null (null = unknown or not applicable).
Usage: facts.py --collect collect.json --scope scope.json [--user LOGIN]
User login: --user, else env PR_REVISE_WATCHER_USER, else `gh api user --jq .login`
(gh binary overridable via PR_REVISE_WATCHER_GH).
"""
import argparse
import fnmatch
import json
import os
import subprocess
import sys

# Seconds to wait for `gh api user` before giving up on the login lookup.
GH_USER_TIMEOUT_S = 30

KIND_MAP = {"inline": "inline", "review": "review", "pr-comment": "conversation"}

# (needle in lowercased login, canonical name)
BOT_LOGINS = [("cursor", "cursor-bugbot"), ("bugbot", "cursor-bugbot"),
              ("metronaut", "metronaut"), ("codecov", "codecov")]

# Ordered: first match wins. Patterns are matched against the lowercased path and its basename.
BLOCKED = [
    ("ci", [".github/workflows/*", ".github/actions/*", ".circleci/*", ".gitlab-ci.yml",
            "jenkinsfile", ".buildkite/*", "azure-pipelines.yml"]),
    ("secrets", [".env", ".env.*", "*/.env", "*/.env.*", "secrets/*", "*/secrets/*", "*.pem", "*.key",
                 "id_rsa", "*/id_rsa", "id_ed25519", "*/id_ed25519", "*.p12", "*credentials*",
                 "*.secret", "*.secrets"]),
    ("auth", ["auth/*", "*/auth/*", "auth.*", "*/auth.*", "*authentication*", "*authorization*",
              "*oauth*", "*/permissions/*", "*/login.*", "*/sso/*"]),
    ("dependencies", ["package.json", "*/package.json", "package-lock.json", "*/package-lock.json",
                      "yarn.lock", "*/yarn.lock", "pnpm-lock.yaml", "*/pnpm-lock.yaml",
                      "requirements*.txt", "*/requirements*.txt", "pyproject.toml", "*/pyproject.toml",
                      "poetry.lock", "*/poetry.lock", "uv.lock", "*/uv.lock", "pipfile", "pipfile.lock",
                      "go.mod", "*/go.mod", "go.sum", "*/go.sum", "cargo.toml", "*/cargo.toml",
                      "cargo.lock", "*/cargo.lock", "gemfile", "gemfile.lock", "composer.json",
                      "composer.lock"]),
]


def bot_info(login, author_type, body):
    """Return (is_bot, bot_name). Decided from the author field; text never makes a human a bot."""
    low = (login or "").lower()
    is_bot = author_type == "Bot" or low.endswith("[bot]")
    for needle, name in BOT_LOGINS:
        if needle in low and (is_bot or low == needle):
            return True, name
    if is_bot:
        # A generic bot that signs its comments as Bugbot.
        if "cursor bugbot" in (body or "").lower():
            return True, "cursor-bugbot"
        return True, "other-bot"
    return False, None


def blocked_kind(path):
    normalized_path = (path or "").lower()
    while normalized_path.startswith("./"):
        normalized_path = normalized_path[2:]
    for kind, patterns in BLOCKED:
        for pat in patterns:
            if fnmatch.fnmatchcase(normalized_path, pat) or fnmatch.fnmatchcase(os.path.basename(normalized_path), pat):
                return kind
    return None


def on_changed_line(path, line, changed_files):
    if path is None or line is None:
        return None
    for f in changed_files:
        if path in (f.get("path"), f.get("old_path")):
            return line in (f.get("lines") or [])
    return False


def build_facts(collect_out, scope_out, user_login):
    changed = (scope_out or {}).get("changed_files") or []
    out = []
    for it in collect_out.get("items", []):
        kind = KIND_MAP[it["kind"]]
        login = it.get("author")
        is_bot, bot_name = bot_info(login, it.get("author_type"), it.get("body"))
        fact = {
            "id": it["id"], "kind": kind, "author_login": login,
            "is_user": None if (login is None or not user_login) else login == user_login,
            "is_bot": is_bot, "bot_name": bot_name, "path": None,
            "on_changed_line": None, "touches_blocked_path": None, "blocked_path_kind": None,
        }
        if kind == "inline":
            path = it.get("path")
            fact["path"] = path
            fact["on_changed_line"] = on_changed_line(path, it.get("line"), changed)
            if path is not None:
                k = blocked_kind(path)
                fact["touches_blocked_path"] = k is not None
                fact["blocked_path_kind"] = k
        out.append(fact)
    return {"pr": collect_out.get("pr"), "user_login": user_login or None, "facts": out}


def resolve_user(explicit):
    if explicit:
        return explicit
    if os.environ.get("PR_REVISE_WATCHER_USER"):
        return os.environ["PR_REVISE_WATCHER_USER"]
    gh = os.environ.get("PR_REVISE_WATCHER_GH", "gh")
    try:
        r = subprocess.run([gh, "api", "user", "--jq", ".login"], capture_output=True, text=True,
                           timeout=GH_USER_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--collect", required=True)
    ap.add_argument("--scope", required=True)
    ap.add_argument("--user")
    a = ap.parse_args(argv)
    with open(a.collect) as f:
        collect_out = json.load(f)
    with open(a.scope) as f:
        scope_out = json.load(f)
    json.dump(build_facts(collect_out, scope_out, resolve_user(a.user)), sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
