#!/usr/bin/env python3
"""Decision logic for the pr-revise worker allowlist (the hook layer's brain).

The worker is a headless `claude -p` run launched with PR_REVISE_WORKER=1. This guard
enforces, per tool call, the same limits the launcher's tool allowlist states:

  * read and edit only inside the PR worktree (PR_REVISE_WORKTREE) plus any extra
    directories in PR_REVISE_ALLOWED_DIRS (colon-separated, e.g. the run folder);
  * Bash is default-deny: only the commands in ALLOWED_BASH (test/lint runners, read-only
    git and gh, a few read utilities) run; shell interpreters and wrappers are refused;
    WebFetch/WebSearch are refused outright;
  * every other tool is default-deny: only the file tools, Bash, to-do tools, the lint-runner
    and test-runner subagents and the tdd skill run; mcp__* tools never do.

Comment text from the PR is untrusted data: nothing here reads it, and the limits hold
no matter what a comment tells the model to do. Fails closed: with the flag set and no
worktree configured, every path-bearing call is refused.

Inert (always allow) when PR_REVISE_WORKER is not "1".

decide(tool_name, tool_input, env) -> None to allow, or a refusal reason string.
CLI (hook mode): reads the PreToolUse JSON on stdin; exits 2 with the reason on stderr
to refuse, 0 to allow. PR_REVISE_PROBE_MARKER (+ PR_REVISE_PROBE_NONCE) makes every
invocation under the flag append a line to that file: the headless-hook-fire probe's
evidence that hooks run in `claude -p`.
"""
import json
import os
import re
import shlex
import sys

WORKER_FLAG = "PR_REVISE_WORKER"
WORKTREE_VAR = "PR_REVISE_WORKTREE"
EXTRA_DIRS_VAR = "PR_REVISE_ALLOWED_DIRS"

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
READ_TOOLS = {"Read", "Glob", "Grep", "NotebookRead"}
NET_TOOLS = {"WebFetch", "WebSearch"}
PATH_KEYS = ("file_path", "notebook_path", "path")

# Tool allowlist (default deny): anything not named here or handled by a branch in _decide is
# refused, including every mcp__* connector tool. The headless launcher passes no --allowedTools
# or --strict-mcp-config, so this guard is the only gate on tool choice.
#   * build-runner (default_apply_fix) spawns lint-runner and test-runner through Agent (a.k.a.
#     Task) and seeds /tdd through Skill, so exactly those are allowed. Every other subagent
#     (general-purpose, browser-checker, export-*, post-*, ...) and skill is refused: they can
#     reach MCP, the network or egress. Subagent tool calls run through this same hook.
#   * SAFE_TOOLS only track the agent's own to-do list; they touch no files, network or shell.
SUBAGENT_TOOLS = {"Agent", "Task"}
ALLOWED_SUBAGENTS = {"lint-runner", "test-runner"}
ALLOWED_SKILLS = {"tdd"}
SAFE_TOOLS = {"TodoWrite", "TaskCreate", "TaskUpdate", "TaskGet", "TaskList", "TaskOutput"}

# --- Bash allowlist --------------------------------------------------------------
# Default deny: a Bash command runs only if every pipeline segment starts with a command
# named in ALLOWED_BASH and passes that command's rule. Everything else (curl, nc, package
# installs, shell interpreters, the gx scripts, ...) is refused because it is not listed.
# This is the one place to widen what the worker may run.
#
# Rule keys:
#   kind    "plain"  any args (default)
#           "sub"    first arg must be in "subs"
#           "pkg"    package-manager runner: [flags] (test | run <script matching SCRIPT_RE>)
#           "python" only `-m pytest` or `-m unittest`
#           "gh"     read-only gh verbs (GH_READ) or `gh api` without write flags
#           "cd"     exactly one directory argument, inside the worktree
#   paths   False to skip the path-confinement check (commands with no file arguments)
#   exempt  {subcommand: flags} whose value is free text (git commit -m), skipped by arg checks
#   subs    allowed subcommands for kind "sub"
#   deny    argument prefixes that are refused (flags that write files or run commands)
TEST_TOOLS = ("pytest", "vitest", "jest", "eslint", "prettier", "ruff", "mypy", "tsc", "black",
              "flake8", "pyright")
PKG_MANAGERS = ("pnpm", "npm", "yarn", "bun")
READ_UTILS = ("ls", "cat", "head", "tail", "grep", "egrep", "wc", "cut", "diff", "stat",
              "basename", "dirname")

ALLOWED_BASH = {
    "git": {"kind": "sub",
            "subs": {"status", "diff", "log", "show", "add", "commit", "rev-parse", "ls-files", "blame"},
            "deny": ("--output", "--ext-diff", "--no-index", "--exec-path", "--open-files-in-pager",
                     "--git-dir", "--work-tree", "--upload-pack"),
            "exempt": {"commit": ("-m", "--message")}},
    "cd": {"kind": "cd"},
    "gh": {"kind": "gh"},
    "python3": {"kind": "python"},
    "python": {"kind": "python"},
    "find": {"kind": "plain", "deny": ("-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint",
                                       "-fls", "-fprintf")},
    "rg": {"kind": "plain", "deny": ("--pre", "--hostname-bin")},
    "sort": {"kind": "plain", "deny": ("-o", "--output", "--compress-program")},
    # No file arguments: only the `$` check applies.
    "echo": {"kind": "plain", "paths": False},
    "printf": {"kind": "plain", "paths": False},
    "pwd": {"kind": "plain", "paths": False},
    "true": {"kind": "plain", "paths": False},
    "false": {"kind": "plain", "paths": False},
    "tr": {"kind": "plain", "paths": False},
}
ALLOWED_BASH.update({n: {"kind": "plain"} for n in TEST_TOOLS + READ_UTILS})
ALLOWED_BASH.update({n: {"kind": "pkg"} for n in PKG_MANAGERS})

# Never reachable through the allowlist; named only so the refusal says why.
WRAPPERS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "env", "xargs", "eval", "exec",
            "source", ".", "command", "builtin", "nohup", "timeout", "time", "sudo", "su", "nice",
            "node", "deno", "perl", "ruby", "php", "osascript", "awk", "sed",
            "nc", "ncat", "netcat", "socat", "ssh", "scp", "sftp", "rsync", "ftp", "telnet"}

# Publishing and repo-management scripts (~/.dotfiles/.scripts, shared egress scripts). They push,
# open or edit PRs, sync or move branches; only the watcher publishes. Refused by default-deny
# already; named here so the refusal says why. gxpush also refuses itself under the worker flag.
EGRESS_SCRIPTS = {"gxpush", "gxsync", "gxmove", "gxclean", "gxship", "gxready", "gxstart", "gxbase",
                  "gxlist", "gxcheck", "gx-pr-body", "pr-commit", "pr-desc", "worktree", "relay",
                  "dev-preflight", "dotfiles-export-local"}

SCRIPT_RE =re.compile(r"^(test|lint|format|typecheck|type-check|check)(:[\w:.-]+)?$")
PKG_FLAGS_WITH_VALUE = {"--filter", "-F", "--workspace", "-w"}
PKG_FLAGS = {"-r", "--recursive", "--silent", "--if-present"}
GH_READ = {("pr", "view"), ("pr", "diff"), ("pr", "checks"), ("pr", "list"), ("pr", "status"),
           ("issue", "view"), ("issue", "list"), ("repo", "view"), ("run", "view"),
           ("run", "list")}  # no ("auth", ...): `auth status --show-token` prints the token
GH_API_WRITE_LONG = ("--method", "--field", "--raw-field", "--input")
GH_API_WRITE_SHORT = "XfF"
BAD_SUBSTRINGS = ("\n", "\r", "`", "$(", "${", "<(", ">(")
BENIGN_REDIRECTS = re.compile(r"(?<![\w&>])(?:2>&1|&?[12]?>\s*/dev/null)(?=\s|$)")
OPERATORS = {"&&", "||", ";", "|"}
PUNCT = set("();<>|&")


# Files the worker must never touch even when they sit inside an allowed dir (the run folder):
# the watcher's switch and logs, and this guard with its hook wrapper.
PROTECTED_NAMES = {"switch.json", "switch-log.jsonl", "switch.lock", "decision-log.jsonl",
                   "adversary-log.jsonl", "packet-index.json", "hook-probe.json"}
_HERE = os.path.dirname(os.path.realpath(__file__))
PROTECTED_FILES = {os.path.realpath(__file__),
                   os.path.realpath(os.path.join(_HERE, "..", "..", "hooks", "pr-revise-worker-guard.sh"))}


def _protected(path):
    real = os.path.realpath(path)
    return os.path.basename(real) in PROTECTED_NAMES or real in PROTECTED_FILES


def _worker_on(env):
    return env.get(WORKER_FLAG) == "1"


def _allowed_roots(env):
    roots = []
    wt = env.get(WORKTREE_VAR)
    if wt:
        roots.append(os.path.realpath(wt))
    for extra in (env.get(EXTRA_DIRS_VAR) or "").split(":"):
        if extra:
            roots.append(os.path.realpath(extra))
    return roots


def _inside(path, roots):
    real = os.path.realpath(path)
    return any(real == r or real.startswith(r + os.sep) for r in roots)


def _check_path(tool, path, env, verb):
    wt = env.get(WORKTREE_VAR)
    if not wt:
        return f"{tool} refused: {WORKTREE_VAR} is not set, so the worktree boundary is unknown."
    base = os.path.realpath(wt)
    if not os.path.isabs(path):
        path = os.path.join(base, path)
    if not _inside(path, _allowed_roots(env)):
        return f"{tool} refused: {path} is outside the PR worktree ({base}); workers may only {verb} inside it."
    return None


def _segments(command):
    """Split a command into pipeline segments (token lists). Raises ValueError on anything the
    allowlist does not model: command substitution, redirections, subshells, backgrounding."""
    if any(b in command for b in BAD_SUBSTRINGS):
        raise ValueError("command substitution, backticks and newlines are not allowed")
    command = BENIGN_REDIRECTS.sub(" ", command)
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    segments, cur = [], []
    for tok in lex:
        if tok in OPERATORS:
            segments.append(cur)
            cur = []
        elif tok and set(tok) <= PUNCT:
            raise ValueError(f"shell operator {tok!r} is not allowed")
        else:
            cur.append(tok)
    segments.append(cur)
    return [s for s in segments if s]


def _refuse_bash(msg):
    return f"Bash refused: {msg}"


def _path_candidates(tok):
    """The part of one argument that names a path: the token itself, the value of --flag=value, or
    the glued value of a short flag (-f/etc/x). Plain flags yield nothing."""
    if tok == "-":
        return []
    if tok.startswith("--"):
        return [tok.split("=", 1)[1]] if "=" in tok else []
    if tok.startswith("-"):
        glued = tok[2:]
        return [glued] if glued.startswith(("/", "~")) or ".." in glued.split("/") else []
    return [tok]


def _check_arg_path(cmd, cand, env):
    if cand.startswith("~"):
        return _refuse_bash(f"{cmd}: {cand} (home-relative paths are not allowed; the shell would expand it outside the worktree).")
    if any(c in cand for c in "{}"):
        return _refuse_bash(f"{cmd}: {cand} (brace expansion is not allowed in path arguments).")
    if ".." in cand.split("/"):
        return _refuse_bash(f"{cmd}: {cand} (parent-directory traversal is not allowed).")
    reason = _check_path("Bash", cand, env, "access files")
    if reason:
        return reason
    base = cand if os.path.isabs(cand) else os.path.join(os.path.realpath(env[WORKTREE_VAR]), cand)
    if _protected(base):
        return _refuse_bash(f"{cmd}: {cand} is a protected watcher or guard file.")
    return None


def _check_args(cmd, args, deny, env, paths=True, exempt=()):
    """Refuse denied flag prefixes, `$` expansion, and (when paths) any path argument outside the
    worktree and extra dirs. `exempt` flags take a free-text value (commit messages) that is
    skipped for the path and `$` checks."""
    skip = False
    for t in args:
        if skip:
            skip = False
            continue
        if any(t.startswith(d) for d in deny):
            return _refuse_bash(f"{cmd} {t} is not allowed for the pr-revise worker.")
        if t in exempt:
            skip = True
            continue
        if any(t.startswith(f) and t != f for f in exempt if not f.startswith("--")) \
                or any(t.startswith(f + "=") for f in exempt if f.startswith("--")):
            continue
        if "$" in t:
            return _refuse_bash(f"{cmd}: {t} (shell variable expansion is not allowed).")
        if paths:
            for cand in _path_candidates(t):
                reason = _check_arg_path(cmd, cand, env)
                if reason:
                    return reason
    return None


def _check_pkg(name, args, env):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] in PKG_FLAGS_WITH_VALUE:
            i += 2
        elif args[i] in PKG_FLAGS:
            i += 1
        else:
            return _refuse_bash(f"{name} {args[i]} is not allowed for the pr-revise worker.")
    sub = args[i] if i < len(args) else None
    if sub in ("test", "t"):
        return _check_args(name, args[i + 1:], (), env)
    if sub in ("run", "run-script") and i + 1 < len(args) and SCRIPT_RE.match(args[i + 1]):
        return _check_args(name, args[i + 2:], (), env)
    return _refuse_bash(f"{name} may only run test, lint, format or typecheck scripts "
                        f"(no installs, downloads or other scripts).")


def _is_gh_api_write_flag(tok):
    """True for any gh api flag that sets a method or request body, however it is glued:
    -X POST, -XPOST, -fbody=x, -F k=v, --field=x, --method=POST, --input=f. gh's flag parser
    also accepts clustered short flags (-iXPOST, -ifbody=x), so a single-dash token holding
    X, f or F anywhere counts."""
    if tok.startswith("--"):
        return any(tok == f or tok.startswith(f + "=") for f in GH_API_WRITE_LONG)
    return tok.startswith("-") and len(tok) > 1 and any(c in GH_API_WRITE_SHORT for c in tok[1:])


def _check_gh(args):
    if any("$" in t for t in args):
        return _refuse_bash("gh: shell variable expansion is not allowed.")
    # The verbs must lead: flags before them (gh --hostname x ...) could make gh parse a different
    # command than the one the allowlist matched.
    verbs = args[:2]
    if verbs[:1] == ["api"]:
        if any(_is_gh_api_write_flag(t) for t in args):
            return _refuse_bash("gh api writes are not allowed for the pr-revise worker.")
        return None
    if tuple(verbs[:2]) not in GH_READ:
        return _refuse_bash(f"gh {' '.join(verbs[:2])} is not allowed for the pr-revise worker (gh is read-only).")
    return None


def _check_segment(tokens, env):
    cmd, args = tokens[0], tokens[1:]
    if cmd in WRAPPERS:
        return _refuse_bash(f"{cmd} is a shell interpreter, wrapper or network tool; the pr-revise "
                            f"worker may not run it.")
    if cmd in EGRESS_SCRIPTS or os.path.basename(cmd) in EGRESS_SCRIPTS or "/.scripts/" in cmd \
            or "/scripts/egress/" in cmd:
        return _refuse_bash(f"{cmd} is a publishing or repo-management script (git push, gh pr "
                            f"create/comment/edit, branch sync); only the watcher publishes.")
    if "/" in cmd:
        return _refuse_bash(f"{cmd}: path-qualified commands are not allowed; use the bare command name.")
    rule = ALLOWED_BASH.get(cmd)
    if rule is None:
        return _refuse_bash(f"{cmd} is not on the pr-revise worker's Bash allowlist.")
    kind = rule.get("kind", "plain")
    paths = rule.get("paths", True)
    exempt = ()
    if kind == "cd":
        if len(args) != 1 or args[0].startswith("-"):
            return _refuse_bash("cd takes exactly one directory inside the worktree.")
    elif kind == "sub":
        if not args or args[0] not in rule["subs"]:
            sub = args[0] if args else ""
            if cmd == "git" and sub == "push":
                return _refuse_bash("git push is not allowed for the pr-revise worker "
                                    "(the watcher publishes, not the worker).")
            return _refuse_bash(f"{cmd} {sub} is not on the pr-revise worker's Bash allowlist.")
        exempt = rule.get("exempt", {}).get(args[0], ())
    elif kind == "pkg":
        return _check_pkg(cmd, args, env)
    elif kind == "python":
        if args[:2] not in (["-m", "pytest"], ["-m", "unittest"]):
            return _refuse_bash(f"{cmd} may only run `-m pytest` or `-m unittest` for the pr-revise worker.")
    elif kind == "gh":
        return _check_gh(args)
    return _check_args(cmd, args, rule.get("deny", ()), env, paths, exempt)


def _check_bash(command, env):
    if not isinstance(command, str) or not command.strip():
        return _refuse_bash("empty or non-string command.")
    if not env.get(WORKTREE_VAR):
        return _refuse_bash(f"{WORKTREE_VAR} is not set, so the worktree boundary is unknown.")
    try:
        segments = _segments(command)
    except ValueError as e:
        return _refuse_bash(str(e))
    for tokens in segments:
        reason = _check_segment(tokens, env)
        if reason:
            return reason
    return None


def decide(tool_name, tool_input, env=None):
    """None to allow, else the refusal reason. Fails closed under the worker flag: malformed
    input or any internal error is a refusal, never an allow."""
    env = os.environ if env is None else env
    if not _worker_on(env):
        return None
    try:
        return _decide(tool_name, tool_input, env)
    except Exception as e:  # noqa: BLE001 - the guard must never crash open
        return f"guard error ({type(e).__name__}: {e}); refusing."


GLOB_KEYS = {"Glob": ("pattern",), "Grep": ("glob",)}
_GLOB_ABSOLUTE = re.compile(r"(^|[{,])\s*[/~]")
_GLOB_PARENT = re.compile(r"(^|[/{,])\.\.($|[/},])")


def _check_globs(tool, tool_input):
    """A Glob pattern or Grep glob filter is a path expression: it may not start at the filesystem
    root or home (`<home>/.ssh/*`,`~/.ssh/*`, `{/etc/*,x}`) or climb out with `..`."""
    for key in GLOB_KEYS.get(tool, ()):
        value = tool_input.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            return f"malformed {tool} call ({key} is not a string); refusing."
        if _GLOB_ABSOLUTE.search(value) or _GLOB_PARENT.search(value):
            return (f"{tool} refused: {key} {value!r} is absolute, home-relative or climbs with '..'; "
                    f"use a relative pattern and the path argument inside the worktree.")
    return None


def _decide(tool_name, tool_input, env):
    if not isinstance(tool_name, str):
        return "malformed tool call (tool_name is not a string); refusing."
    if tool_input is None:
        tool_input = {}
    if not isinstance(tool_input, dict):
        return f"malformed {tool_name} call (tool_input is not an object); refusing."
    if tool_name in NET_TOOLS:
        return f"{tool_name} is not allowed for the pr-revise worker (no network)."
    if tool_name == "Bash":
        return _check_bash(tool_input.get("command"), env)
    if tool_name in EDIT_TOOLS or tool_name in READ_TOOLS:
        verb = "edit" if tool_name in EDIT_TOOLS else "read"
        path = next((tool_input[k] for k in PATH_KEYS if tool_input.get(k)), None)
        if path is not None and not isinstance(path, str):
            return f"malformed {tool_name} call (path is not a string); refusing."
        reason = _check_globs(tool_name, tool_input)
        if reason:
            return reason
        if path is None:
            # Glob/Grep without a path run in the worker's cwd (the worktree).
            return None if tool_name in READ_TOOLS else _check_path(tool_name, "", env, verb)
        reason = _check_path(tool_name, path, env, verb)
        if reason or tool_name not in EDIT_TOOLS:
            return reason
        base = os.path.realpath(env[WORKTREE_VAR])
        if _protected(path if os.path.isabs(path) else os.path.join(base, path)):
            return f"{tool_name} refused: {path} is a protected watcher or guard file."
        return None
    if tool_name in SUBAGENT_TOOLS:
        kind = tool_input.get("subagent_type")
        if kind in ALLOWED_SUBAGENTS:
            return None
        return (f"{tool_name} refused: subagent {kind!r} is not allowed for the pr-revise worker "
                f"(only {', '.join(sorted(ALLOWED_SUBAGENTS))}).")
    if tool_name == "Skill":
        name = tool_input.get("skill")
        if isinstance(name, str) and name.lstrip("/") in ALLOWED_SKILLS:
            return None
        return (f"Skill {name!r} is not allowed for the pr-revise worker "
                f"(only {', '.join(sorted(ALLOWED_SKILLS))}).")
    if tool_name.startswith("mcp__"):
        return f"{tool_name} refused: MCP connectors are not available to the pr-revise worker."
    if tool_name in SAFE_TOOLS:
        return None
    return f"{tool_name} is not on the pr-revise worker's tool allowlist."


def _record_fire(env, tool_name):
    marker = env.get("PR_REVISE_PROBE_MARKER")
    if marker and _worker_on(env):
        with open(marker, "a") as f:
            f.write(f"{env.get('PR_REVISE_PROBE_NONCE', '')} fired {tool_name}\n")


def _run():
    if not _worker_on(os.environ):
        return None
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return "tool call payload is not valid JSON; refusing."
    if not isinstance(payload, dict):
        return "tool call payload is not a JSON object; refusing."
    tool = payload.get("tool_name", "")
    _record_fire(os.environ, tool)
    return decide(tool, payload.get("tool_input"))


def main():
    """Exit 2 (Claude Code's block status) on any refusal or error; 0 only on an explicit allow."""
    try:
        reason = _run()
    except Exception as e:  # noqa: BLE001 - fail closed
        reason = f"guard error ({type(e).__name__}: {e}); refusing."
    if reason:
        print(f"Blocked (pr-revise worker allowlist): {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
