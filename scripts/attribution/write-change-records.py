#!/usr/bin/env python3
"""write-change-records.py — write one change record per merged PR on main.

What: scans merge commits and squash commits on the first-parent line of a branch (default
  main) that touch claude-code-shared/** and writes one record per change to
  attribution/change-records/<change_id>.json, keyed by merged_sha (the merge, squash or direct
  commit; base_sha is its first parent). Every first-parent commit is a candidate, with or
  without a `(#N)` subject suffix or lane trailer. Only changes that touch skill, agent,
  contract, hook or script files get a record; changes that only add learning rows, edit
  config/resources, change tests or touch files elsewhere get none. Records follow contracts/change-record-schema.json.
  Lane comes from commit trailers (resources/change-record-trailers.md): `Seed-Id: <id>` is
  lane seed, `Learning-Ids: <id>,<id>` is lane learnings (ids land in source_refs), neither
  is lane manual.
When: on demand, and from the weekly attribution job. Passive: reads git history, writes only
  record files, never touches the repo's refs, index or worktree, so it can never block or
  alter a merge. The one exception is --commit, which commits the new records and pushes them
  (attribution/change_records_commit.py, attribution/change_records_push.py). Idempotent: a merge that already has a record is skipped, and existing
  record files are never rewritten. Merges found not to qualify are remembered in
  <git dir>/change-records-ignored.json (keyed by --prefix) so later runs skip them without
  running git. Each entry carries a hash of the classification rules (classify_path
  and KIND_PRIORITY); when the rules change the entry is discarded and those merges are evaluated
  again. A dry run never writes it.

Usage:
  write-change-records.py [--repo PATH] [--since WHEN] [--ref REF] [--out-dir DIR]
                          [--prefix DIR/] [--target-repo ORG/REPO] [--dry-run] [--commit]

  --repo         git repo to scan (default: the repo containing the current directory)
  --since        only merges committed after this (git date, default "60 days ago")
  --ref          branch to scan (default main, falling back to HEAD)
  --out-dir      where records go (default: the change-records folder from scripts/shared/change_records_path.py)
  --prefix       directory inside the repo that holds the toolkit (default claude-code-shared/)
  --target-repo  Org/Repo to record (default: parsed from the origin remote, else the dir name)
  --dry-run      report what would be written without creating anything
  --commit       commit the new records, then push them to origin/main when they are the only
                 unpushed work on main (otherwise a "warning:" line; exit code unaffected)

Importable: list_merges, classify_path, derive_sections, build_record, write_change_records.
"""
import argparse
import hashlib
import inspect
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SHARED = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SHARED / "scripts" / "shared"))

from change_records_path import change_records_path  # noqa: E402
from md_headings import heading_map  # noqa: E402  (one heading parser, shared with validate-escape-point)

SCHEMA_PATH = SHARED / "contracts" / "change-record-schema.json"

DEFAULT_PREFIX = "claude-code-shared/"
DEFAULT_SINCE = "60 days ago"
SCHEMA_VERSION = "1"
RUN_LOOKUP_LIMIT = 3  # recent CI runs inspected per commit
CHANGE_ID_HEX = 12  # leading sha hex chars in a chg- id; attribution/change-revert.sh matches {12}
IGNORED_CACHE_NAME = "change-records-ignored.json"  # in the git dir: {prefix: {"rules": hash, "shas": [merge sha, ...]}}

# Order decides the record's single `kind` when a merge touches several.
KIND_PRIORITY = ["skill", "agent", "contract", "hook", "script"]

HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
PREAMBLE = "(preamble)"
TRAILER_RE = re.compile(r"^(Seed-Id|Learning-Ids):[ \t]*(.*?)[ \t]*$", re.IGNORECASE)
TRAILER_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


def git(repo, *args, check=True, timeout=None, stdin_bytes=None):
    """Run git in repo. timeout=None (the default) is untimed; a caller opts in per call.

    An exceeded timeout raises subprocess.TimeoutExpired. stdin_bytes, when given, is fed to
    git's stdin (used by `cat-file --batch`); the undecoded output stays on proc.stdout_bytes.
    """
    # Bytes, decoded by hand: text=True would translate a bare \r to \n and shift line numbers.
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, check=False, timeout=timeout,
        input=stdin_bytes,
    )
    proc.stdout_bytes = proc.stdout
    proc.stdout = proc.stdout.decode("utf-8", errors="replace")
    proc.stderr = proc.stderr.decode("utf-8", errors="replace")
    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(
            proc.returncode, ["git", *args], proc.stdout, proc.stderr
        )
    return proc


def resolve_ref(repo, ref):
    if ref and git(repo, "rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0:
        return ref
    return "HEAD"


def list_merges(repo, ref, since):
    """Changes on the first-parent line of ref, oldest first.

    Each entry is either a merge commit (hand-made PRs land as `Merge pull request #N ...`) or
    a squash commit (a single-parent commit straight on the line). Both record the commit as
    `sha` and its first parent as `base_sha`. Root commits have no base and are skipped.
    `message` is the full commit message; `parents` lists every parent (merges have 2+).
    """
    args = ["log", "--first-parent", "--reverse",
            "--format=%H%x1f%P%x1f%cI%x1f%s%x1f%B%x1e"]
    if since:
        args.append(f"--since={since}")
    args.append(ref)
    merges = []
    for record in git(repo, *args).stdout.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        sha, parents, merged_at, subject, message = record.split("\x1f", 4)
        parent_list = parents.split()
        if not parent_list:
            continue
        merges.append({
            "sha": sha,
            "base_sha": parent_list[0],
            "parents": parent_list,
            "is_merge": len(parent_list) > 1,
            "merged_at": merged_at,
            "subject": subject,
            "message": message,
        })
    return merges


def classify_path(rel):
    """Classify a path relative to the toolkit dir.

    Returns (kind, unit) where unit is a '<kind>:<name>' string or None, or None when the path
    is not a skill, agent, contract, hook or script file (config, resources, tests, learnings...).
    """
    parts = rel.split("/")
    top = parts[0]
    if top == "skills" and len(parts) >= 3:
        return "skill", f"skill:{parts[1]}"
    if top == "agents" and len(parts) >= 2 and parts[-1] != "registry.json":
        return "agent", f"agent:{Path(parts[-1]).stem}"
    if top == "contracts" and len(parts) == 2:
        return "contract", f"contract:{Path(parts[1]).stem}"
    if top == "hooks" and len(parts) >= 2:
        return "hook", f"hook:{'/'.join(parts[1:])}"
    if top == "scripts" and len(parts) >= 2 and parts[1] != "tests":
        return "script", f"script:{'/'.join(parts[1:])}"
    return None


def changed_line_ranges(diff_text):
    """New-side (start, count) pairs from a -U0 diff."""
    ranges = []
    for line in diff_text.split("\n"):
        hunk = HUNK_RE.match(line)
        if hunk:
            ranges.append((int(hunk.group(1)), int(hunk.group(2)) if hunk.group(2) is not None else 1))
    return ranges


def _sections_for_ranges(ranges, text):
    """Headings of the markdown sections that the new-side `ranges` fall under in `text`."""
    by_line = heading_map(text)
    last = len(by_line) - 1
    found = set()
    for start, count in ranges:
        lines = range(start, start + count) if count > 0 else [start]
        for line_no in lines:
            line_no = min(max(line_no, 0), last)
            found.add(by_line[line_no] if line_no >= 1 and by_line[line_no] else PREAMBLE)
    return sorted(found)


def _derive_sections_single(repo, base_sha, merged_sha, path, timeout=None):
    """One path: one `git diff` plus one `git show`."""
    diff = git(repo, "diff", "-U0", "--no-renames", base_sha, merged_sha, "--", path,
               timeout=timeout).stdout
    ranges = changed_line_ranges(diff)
    if not ranges:
        return []
    shown = git(repo, "show", f"{merged_sha}:{path}", check=False, timeout=timeout)
    if shown.returncode != 0:  # deleted file: nothing on the new side
        return []
    return _sections_for_ranges(ranges, shown.stdout)


def _split_diff_by_file(diff_text, paths):
    """{path: that file's diff text} for each of `paths` that has a plain `diff --git` header.

    A path whose name git quotes (tab, quote, backslash, newline) has no matching header and is
    absent from the result; the caller handles it separately.
    """
    headers = {f"diff --git a/{path} b/{path}": path for path in paths}
    per_file, current = {}, None
    for line in diff_text.split("\n"):
        if line.startswith("diff --git "):
            current = headers.get(line)
            if current is not None:
                per_file[current] = []
        elif current is not None:
            per_file[current].append(line)
    return {path: "\n".join(lines) for path, lines in per_file.items()}


def _blob_texts(repo, merged_sha, paths, timeout=None):
    """{path: file text at merged_sha} via one `git cat-file --batch`; deleted paths omitted."""
    request = "".join(f"{merged_sha}:{path}\n" for path in paths).encode("utf-8")
    out = git(repo, "cat-file", "--batch", timeout=timeout, stdin_bytes=request).stdout_bytes
    texts, pos = {}, 0
    for path in paths:
        end = out.index(b"\n", pos)
        header = out[pos:end].decode("utf-8", errors="replace").split()
        pos = end + 1
        if len(header) == 3 and header[1] == "blob":
            size = int(header[2])
            texts[path] = out[pos:pos + size].decode("utf-8", errors="replace")
            pos += size + 1  # the blob is followed by a newline
    return texts


def derive_sections_for_paths(repo, base_sha, merged_sha, paths, timeout=None):
    """{path: section headings} for many paths with a constant number of git subprocesses.

    One `git diff -U0` over all the markdown paths and one `git cat-file --batch` for the files
    that have hunks, instead of a diff and a show per file. A path whose name git quotes in diff
    output falls back to the per-path derivation.
    """
    md_paths = sorted({path for path in paths if path.endswith(".md")})
    if not md_paths:
        return {}
    diff = git(repo, "diff", "-U0", "--no-renames", base_sha, merged_sha, "--", *md_paths,
               timeout=timeout).stdout
    per_file = _split_diff_by_file(diff, md_paths)
    ranges = {path: changed_line_ranges(text) for path, text in per_file.items()}
    with_hunks = [path for path in md_paths if ranges.get(path)]
    texts = _blob_texts(repo, merged_sha, with_hunks, timeout) if with_hunks else {}
    result = {}
    for path in md_paths:
        if path not in per_file:
            result[path] = _derive_sections_single(repo, base_sha, merged_sha, path, timeout)
        elif path in texts:
            result[path] = _sections_for_ranges(ranges[path], texts[path])
        else:  # no hunks, or a deleted file: nothing on the new side
            result[path] = []
    return result


def derive_sections(repo, base_sha, merged_sha, path, timeout=None):
    """Headings of the markdown sections that the diff hunks for `path` fall under."""
    return derive_sections_for_paths(repo, base_sha, merged_sha, [path], timeout).get(path, [])


def changed_paths(repo, base_sha, merged_sha, prefix):
    out = git(repo, "diff", "--name-status", "--no-renames", "-z",
              base_sha, merged_sha, "--", prefix).stdout
    fields = out.split("\0")
    paths = []
    for field_index in range(0, len(fields) - 1, 2):
        paths.append((fields[field_index], fields[field_index + 1]))
    return paths


def parse_lane_trailers(message):
    """(seed_ids, learning_ids) from `Seed-Id:` / `Learning-Ids:` trailer lines in a message.

    Keys are matched case-insensitively at line start. Learning-Ids is a comma-separated list
    and may repeat. Branch commits are untrusted, so a value that does not match
    TRAILER_ID_RE is dropped (it never sets the lane or reaches source_refs).
    See resources/change-record-trailers.md.
    """
    seed_ids, learning_ids = [], []
    for line in message.splitlines():
        trailer = TRAILER_RE.match(line)
        if not trailer:
            continue
        key, value = trailer.group(1).lower(), trailer.group(2)
        if key == "seed-id":
            seed_ids.append(value.strip())
        else:
            learning_ids.extend(item.strip() for item in value.split(","))
    return ([seed_id for seed_id in seed_ids if TRAILER_ID_RE.match(seed_id)],
            [learning_id for learning_id in learning_ids if TRAILER_ID_RE.match(learning_id)])


def branch_messages(repo, merge):
    """Messages of the commits a merge brought in (first parent..each other parent)."""
    messages = []
    for parent in merge.get("parents", [])[1:]:
        proc = git(repo, "log", "--format=%B%x1e", f"{merge['base_sha']}..{parent}", check=False)
        messages.extend(msg for msg in proc.stdout.split("\x1e") if msg.strip())
    return messages


def derive_lane_and_refs(merge, repo=None):
    """Lane and source_refs for a merge or squash commit.

    Seed-Id wins over Learning-Ids; with neither the lane is `manual`. Trailers are read from
    the commit's own message and, for a merge, from the commits it merged in. Seed and
    learning ids go into source_refs verbatim, after the pr:/branch: refs.
    """
    refs = []
    subject = merge["subject"]
    pr_merge = re.match(r"Merge pull request #(\d+) from (\S+)", subject)
    if pr_merge:
        refs.append(f"pr:{pr_merge.group(1)}")
        branch = pr_merge.group(2)
        refs.append(f"branch:{branch.split('/', 1)[1] if '/' in branch else branch}")
    else:
        branch_merge = re.match(r"Merge branch '([^']+)'", subject)
        if branch_merge:
            refs.append(f"branch:{branch_merge.group(1)}")
        else:
            squash = re.search(r"\(#(\d+)\)\s*$", subject)  # squash: "Title (#123)"
            if squash:
                refs.append(f"pr:{squash.group(1)}")

    messages = [merge.get("message", subject)]
    if repo is not None and merge.get("is_merge"):
        messages.extend(branch_messages(repo, merge))
    seed_ids, learning_ids = [], []
    for message in messages:
        message_seed_ids, message_learning_ids = parse_lane_trailers(message)
        seed_ids.extend(message_seed_ids)
        learning_ids.extend(message_learning_ids)

    if seed_ids:
        lane, ids = "seed", seed_ids
    elif learning_ids:
        lane, ids = "learnings", learning_ids
    else:
        return "manual", refs
    for ref_id in ids:
        if ref_id not in refs:
            refs.append(ref_id)
    return lane, refs


def detect_target_repo(repo):
    proc = git(repo, "remote", "get-url", "origin", check=False)
    if proc.returncode == 0:
        remote = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$", proc.stdout.strip())
        if remote:
            return remote.group(1)
    return Path(repo).resolve().name


CI_ARTIFACT_MAX_BYTES = 1_000_000  # per file; the artifact comes from PR-head code, so it is untrusted
CI_MAX_RESULTS = 5000
CI_MAX_KEYS = 20  # schema maxProperties on totals and snapshot_diff
CI_STATUSES = ("pass", "fail")


def _read_artifact_json(path):
    """json.loads of a size-capped artifact file; ValueError when over the cap."""
    if path.stat().st_size > CI_ARTIFACT_MAX_BYTES:
        raise ValueError(f"{path.name}: over {CI_ARTIFACT_MAX_BYTES} bytes")
    return json.loads(path.read_text())


def _valid_results_doc(data):
    """Shape check for a run-all-tests JSON doc: {results: {file: pass|fail}, totals?: {k: int}}."""
    if not isinstance(data, dict) or set(data) - {"results", "totals"}:
        return False
    results = data.get("results")
    if not isinstance(results, dict) or len(results) > CI_MAX_RESULTS:
        return False
    if not all(isinstance(name, str) and status in CI_STATUSES for name, status in results.items()):
        return False
    totals = data.get("totals", {})
    return isinstance(totals, dict) and len(totals) <= CI_MAX_KEYS and all(
        isinstance(name, str) and type(count) is int for name, count in totals.items())


def _valid_diff_doc(data):
    """Shape check for ci-snapshot-diff output: known list fields typed, other values scalar."""
    if not isinstance(data, dict) or len(data) > CI_MAX_KEYS:
        return False
    for key, value in data.items():
        if key in ("newly_failing", "newly_passing", "unchanged"):
            ok = isinstance(value, list) and len(value) <= CI_MAX_RESULTS and all(
                isinstance(item, str) for item in value)
        elif key in ("added", "removed"):
            ok = isinstance(value, list) and len(value) <= CI_MAX_RESULTS and all(
                isinstance(entry, dict) and set(entry) == {"file", "status"}
                and isinstance(entry["file"], str) and entry["status"] in CI_STATUSES
                for entry in value)
        elif key == "totals":
            ok = isinstance(value, dict) and len(value) <= CI_MAX_KEYS and all(
                isinstance(name, str) and type(count) is int for name, count in value.items())
        else:
            ok = value is None or isinstance(value, (bool, int, float, str))
        if not ok:
            return False
    return True


# Total wall-clock budget for all CI lookups in one writer run. Once spent, remaining manual
# records get ci_snapshot null without calling gh (a null is final, so keep it bounded).
CI_LOOKUP_BUDGET_SECONDS = 180


def fetch_ci_snapshot(target_repo, head_sha=None, pr_number=None, timeout=60, deadline=None):
    """The CI base-vs-head test snapshot for a merged PR, or None. Never raises.

    Looks up the Test workflow run for the PR's head sha (a squash commit does not
    carry it, so it is resolved from the PR number) and downloads its `test-snapshot` artifact
    (base.json, head.json, diff.json). All gh access lives here, via `gh` on PATH, so tests
    stub it there. Offline, no gh, no run, no artifact or a malformed one all give None.
    `deadline` is a time.monotonic() value; each gh call is capped to what remains of it.
    """
    import shutil
    import tempfile
    try:
        gh_bin = shutil.which("gh")
        if gh_bin is None:
            return None

        def gh(*args):
            left = timeout if deadline is None else min(timeout, deadline - time.monotonic())
            if left <= 0:
                raise TimeoutError("ci lookup budget spent")
            proc = subprocess.run([gh_bin, *args], capture_output=True, text=True,
                                  timeout=left, check=False)
            return proc.stdout if proc.returncode == 0 else None

        if not head_sha and pr_number:
            out = gh("pr", "view", str(pr_number), "-R", target_repo, "--json", "headRefOid")
            head_sha = json.loads(out).get("headRefOid") if out else None
        if not head_sha:
            return None
        # Only a successful pull_request run is trusted: test.yml runs on pull_request, and a
        # failed, cancelled or differently triggered run is not the PR's test snapshot.
        out = gh("run", "list", "-R", target_repo, "--workflow", "test.yml",
                 "--event", "pull_request", "--status", "success",
                 "--commit", head_sha, "--limit", str(RUN_LOOKUP_LIMIT), "--json", "databaseId")
        for run in (json.loads(out) if out else []):
            with tempfile.TemporaryDirectory() as tmp:
                if gh("run", "download", str(run["databaseId"]), "-R", target_repo,
                      "-n", "test-snapshot", "-D", tmp) is None:
                    continue
                try:
                    files = {side: _read_artifact_json(Path(tmp) / f"{side}.json")
                             for side in ("base", "head")}
                except (OSError, ValueError):
                    continue
                if not all(_valid_results_doc(doc) for doc in files.values()):
                    continue
                try:
                    diff = _read_artifact_json(Path(tmp) / "diff.json")
                except (OSError, ValueError):
                    diff = None
                if diff is not None and not _valid_diff_doc(diff):
                    diff = None
                return {"run_id": run["databaseId"], "head_sha": head_sha,
                        "base": files["base"], "head": files["head"], "diff": diff}
    except Exception:  # informational only: nothing here may block a record
        return None
    return None


def build_record(repo, merge, prefix=DEFAULT_PREFIX, target_repo=None,
                 fetch_ci=True, ci_deadline=None):
    """Build the change record for one merge, or None if it does not qualify."""
    paths = changed_paths(repo, merge["base_sha"], merge["sha"], prefix)
    touched_paths = sorted({p for _, p in paths})
    kinds = set()
    units = set()
    sections = []
    markdown_paths = []
    for status, path in paths:
        rel = path[len(prefix):] if path.startswith(prefix) else path
        cls = classify_path(rel)
        if cls is None:
            continue
        kinds.add(cls[0])
        units.add(cls[1])
        if status != "D":
            markdown_paths.append(path)
    if not kinds:
        return None
    headings_by_path = derive_sections_for_paths(repo, merge["base_sha"], merge["sha"],
                                                 markdown_paths)
    for path, headings in headings_by_path.items():
        for heading in headings:
            sections.append({"path": path, "section": heading})
    lane, source_refs = derive_lane_and_refs(merge, repo)
    ci = {}
    if lane == "manual":  # informational CI snapshot; null when unavailable or skipped
        pr = next((ref[3:] for ref in source_refs if ref.startswith("pr:")), None)
        # No pr: ref (a plain branch merge) means no PR to look a CI run up for: skip gh.
        ci["ci_snapshot"] = fetch_ci_snapshot(
            target_repo or detect_target_repo(repo),
            merge["parents"][1] if merge.get("is_merge") else None, pr,
            deadline=ci_deadline) if fetch_ci and pr else None
    record = {
        "schema_version": SCHEMA_VERSION,
        "change_id": f"chg-{merge['sha'][:CHANGE_ID_HEX]}",
        "lane": lane,
        "source_refs": source_refs,
        "target_repo": target_repo or detect_target_repo(repo),
        "touched_paths": touched_paths,
        "sections": sorted(sections, key=lambda entry: (entry["path"], entry["section"])),
        "touched_units": sorted(units),
        "kind": next(kind for kind in KIND_PRIORITY if kind in kinds),
        "base_sha": merge["base_sha"],
        "merged_sha": merge["sha"],
        "merged_at": merge["merged_at"],
    }
    record.update(ci)
    return record


def load_schema_validator():
    try:
        import jsonschema
    except ImportError:
        return None
    schema = json.loads(SCHEMA_PATH.read_text())
    return lambda rec: jsonschema.validate(rec, schema)


def existing_merged_shas(out_dir):
    shas = {}
    if out_dir.is_dir():
        for record_file in out_dir.glob("*.json"):
            try:
                shas[json.loads(record_file.read_text()).get("merged_sha")] = record_file.name
            except (OSError, ValueError):
                continue
    return shas


def _ignored_cache_path(repo):
    """Where merge shas known not to qualify are remembered: inside the repo's git dir.

    Kept out of the worktree so it never shows up as an untracked or committed file; shared by
    every worktree of the repo. None when the git dir cannot be resolved.
    """
    proc = git(repo, "rev-parse", "--git-common-dir", check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return (Path(repo) / proc.stdout.strip()).resolve() / IGNORED_CACHE_NAME


def classification_rules_hash():
    """Hash of everything that decides whether a commit qualifies: classify_path and KIND_PRIORITY.

    A remembered "does not qualify" answer is only valid under the rules that produced it.
    """
    try:
        source = inspect.getsource(classify_path)
    except (OSError, TypeError):
        source = ""
    payload = json.dumps({"rules": {classify_path.__name__: source}, "kind_priority": KIND_PRIORITY})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def load_ignored_shas(repo, prefix):
    """Merge shas earlier runs found do not qualify under `prefix` (empty when none saved).

    An entry saved under different classification rules, or in an older format without a rules
    hash, is discarded so those merges are evaluated again.
    """
    cache_path = _ignored_cache_path(repo)
    try:
        saved = json.loads(cache_path.read_text()) if cache_path else {}
        entry = saved.get(prefix)
        if not isinstance(entry, dict) or entry.get("rules") != classification_rules_hash():
            return set()
        shas = entry.get("shas", [])
        return {sha for sha in shas if isinstance(sha, str)} if isinstance(shas, list) else set()
    except (OSError, ValueError, AttributeError):
        return set()


def save_ignored_shas(repo, prefix, shas):
    """Remember `shas` as non-qualifying under `prefix`. Best effort: a failure only costs speed."""
    cache_path = _ignored_cache_path(repo)
    if cache_path is None:
        return
    try:
        try:
            saved = json.loads(cache_path.read_text())
            saved = saved if isinstance(saved, dict) else {}
        except (OSError, ValueError):
            saved = {}
        saved[prefix] = {"rules": classification_rules_hash(), "shas": sorted(shas)}
        tmp_path = cache_path.with_name(f"{cache_path.name}.{os.getpid()}.tmp")
        tmp_path.write_text(json.dumps(saved, indent=2) + "\n")
        os.replace(tmp_path, cache_path)
    except OSError:
        pass


def write_change_records(repo, out_dir, since=DEFAULT_SINCE, ref="main",
                         prefix=DEFAULT_PREFIX, target_repo=None, dry_run=False):
    """Write a record for every qualifying merge that has none yet.

    Returns {"written": [...], "skipped": [...], "ignored": [...], "errors": [...]} where the
    first two hold change_ids, ignored holds merge shas that do not qualify.
    """
    repo = Path(repo)
    out_dir = Path(out_dir)
    ref = resolve_ref(repo, ref)
    validate = load_schema_validator()
    have = existing_merged_shas(out_dir)
    known_ignored = load_ignored_shas(repo, prefix)
    newly_ignored = set()
    result = {"written": [], "skipped": [], "ignored": [], "errors": []}
    ci_deadline = time.monotonic() + CI_LOOKUP_BUDGET_SECONDS
    window_shas = set()
    for merge in list_merges(repo, ref, since):
        window_shas.add(merge["sha"])
        if merge["sha"] in have:
            result["skipped"].append(have[merge["sha"]][:-len(".json")])
            continue
        if merge["sha"] in known_ignored:  # an earlier run found it does not qualify: no git
            result["ignored"].append(merge["sha"])
            continue
        try:
            record = build_record(repo, merge, prefix, target_repo,
                                  fetch_ci=not dry_run, ci_deadline=ci_deadline)
            if record is None:
                result["ignored"].append(merge["sha"])
                newly_ignored.add(merge["sha"])
                continue
            if validate:
                validate(record)
        except Exception as exc:  # one bad merge must not stop the rest
            result["errors"].append(f"{merge['sha']}: {exc}")
            continue
        target = out_dir / f"{record['change_id']}.json"
        if target.exists():
            result["skipped"].append(record["change_id"])
            continue
        if not dry_run:
            out_dir.mkdir(parents=True, exist_ok=True)
            if not _write_exclusive(target, json.dumps(record, indent=2) + "\n"):
                result["skipped"].append(record["change_id"])
                continue
        result["written"].append(record["change_id"])
    # list_merges never returns a merge older than the since window again, so remembering it
    # only grows the cache.
    kept_ignored = (known_ignored & window_shas) | newly_ignored
    if kept_ignored != known_ignored and not dry_run:
        save_ignored_shas(repo, prefix, kept_ignored)
    return result


def _write_exclusive(target, text):
    """Write target atomically via a unique temp file; never replace an existing one.

    Returns False if another writer created target first. The hard link fails
    with FileExistsError when target exists, so concurrent hook and weekly runs
    cannot clobber each other and no shared temp name exists.
    """
    import tempfile
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=target.name + ".",
                                    suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        try:
            os.link(tmp_name, target)
        except FileExistsError:
            return False
        return True
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def default_repo():
    proc = subprocess.run(["git", "rev-parse", "--show-toplevel"],
                          capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        sys.exit("not inside a git repo; pass --repo")
    return proc.stdout.strip()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Write change records for merged PRs on main.")
    ap.add_argument("--repo")
    ap.add_argument("--since", default=DEFAULT_SINCE)
    ap.add_argument("--ref", default="main")
    ap.add_argument("--out-dir")
    ap.add_argument("--prefix", default=DEFAULT_PREFIX)
    ap.add_argument("--target-repo")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--commit", action="store_true",
                    help="commit new records (only attribution/change-records/ files) on the current branch, "
                         "then push them to origin/main when they are the only unpushed work")
    args = ap.parse_args(argv)

    if load_schema_validator() is None:
        if args.commit and not args.dry_run:
            print("error: jsonschema is not installed; refusing to write, commit and push "
                  "unvalidated change records (pip3 install jsonschema)", file=sys.stderr)
            return 1
        print("warning: jsonschema is not installed; records are written unvalidated",
              file=sys.stderr)

    prefix = args.prefix if args.prefix.endswith("/") else args.prefix + "/"
    repo = args.repo or default_repo()
    out_dir = args.out_dir or str(change_records_path())
    result = write_change_records(
        repo, out_dir, since=args.since, ref=args.ref, prefix=prefix,
        target_repo=args.target_repo, dry_run=args.dry_run,
    )
    verb = "would write" if args.dry_run else "written"
    for cid in result["written"]:
        print(f"{verb}: {cid}")
    print(f"{len(result['written'])} written, {len(result['skipped'])} skipped, "
          f"{len(result['ignored'])} ignored, {len(result['errors'])} errors")
    for err in result["errors"]:
        print(f"error: {err}", file=sys.stderr)
    if args.commit and not args.dry_run:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from change_records_commit import commit_change_records
        try:
            # Skipped ids too: records a failed earlier commit left untracked are "skipped" now.
            # Only files that git still sees as pending get committed, so tracked ones are no-ops.
            done = commit_change_records(repo, out_dir, result["written"] + result["skipped"])
        except Exception as exc:
            print(f"error: commit failed: {exc}", file=sys.stderr)
            return 1
        print(f"committed {len(done['files'])} record(s): {done['sha'][:12]}" if done["committed"]
              else "nothing to commit")
        # Push is best effort: a problem is a warning in the output, never a failed run.
        from change_records_push import push_change_records
        print(push_change_records(repo, out_dir)["message"])
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
