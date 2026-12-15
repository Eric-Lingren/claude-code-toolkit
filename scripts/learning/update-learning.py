#!/usr/bin/env python3
"""update-learning.py — update status and/or target of an existing learning entry.

Finds a learning entry in unified-learnings.jsonl by UUID, validates the new
values against learning-schema.json, then atomically rewrites the file.

Usage:
    python update-learning.py --id <uuid> [--id <uuid> ...] [--status <s>] [--improves <slug>] [--improves-type <t>]
                              [--merged-sha <sha>] [--reason <text>] [--escape-point <json>]
                              [--pr-url <url>] [--applied-quote <text>] [--applied-at <iso>] [--confidence confirmed|candidate] [--correction-kind <k>] [--process-close | --no-process-close]
                              [--requirements <json> --requirements-source fix|lesson [--force-requirements]]
    python update-learning.py --retarget <uuid>=<slug> [--retarget <uuid>=<slug> ...]

--id may repeat: every named entry gets the same updates in one locked read and one atomic write. All
entries are validated first; if any id is missing or any update is invalid, nothing is written.

--retarget <uuid>=<slug> may repeat: each named entry gets its own improves slug (improves_type skill) on top of
any shared updates, in the same single locked read and atomic write. It stands in for --id; --id and --retarget
may be mixed. Same all-or-nothing validation.

At least one of --status, --improves, --improves-type, --merged-sha, --reason, --escape-point, --pr-url,
--applied-quote, --applied-at, --triaged-at, --confidence, --correction-kind, --process-close, --no-process-close is required.
--confidence promotes (or demotes) a row's confidence; the owner pass in triage uses it to promote a row that
gets an owner from candidate to confirmed.
--correction-kind sets correction_kind. Allowed values are the schema's enum, the same list log-learning.py
holds new rows to (the known kinds plus unsorted).
--applied-quote stores a short verbatim quote of the text an apply added (one line, at most 200 characters), so
write-back can check it at the merged sha.
--applied-at stores the ISO 8601 UTC time (2026-11-17T18:30:00Z) the learning moved to applied; rows applied
before the field existed simply lack it.
--pr-url stores the lane PR URL (lane PR-level metrics); --process-close sets pr_process_close true, so the PR
is left out of the lane rates. --no-process-close removes a stale pr_process_close flag; so does moving a
learning back to --status captured (unless --process-close is passed in the same call).
--requirements takes a JSON array of {requirement_id, text, source_quote} and needs --requirements-source
(fix or lesson). It writes the ledger ONCE: a row that already has requirements is refused unless
--force-requirements is passed. requirement_ids must be unique within the array. A row that gets requirements is
stamped schema_version "3" (rows without requirements stay "2" and stay valid).
--escape-point takes a JSON object {"path": ..., "section": ...} (validated by the schema).
Retarget a misrouted learning: --improves <slug> --improves-type <t> --status captured
Record a merged fix: --status applied --merged-sha <sha>
Reject a learning (never re-proposed): --status rejected --reason "<user's close comment>"
Cluster a learning: --status clustered:<issue#>

Valid status values: captured, applied, stale, invalid, rejected, needs-human-review, clustered:<issue#>
Valid improves_type values: skill, agent, process, contract

The updated entry is validated against learning-schema.json before anything is written.
A status of rejected requires a reason (on the entry already, or passed via --reason).

Environment:
    LOG_LEARNING_DEST — override the learnings/ directory (used by tests).

Exit 0 on success. Exit 1 on any error (printed to stderr).
"""

import argparse
import fcntl
import json
import os
import pathlib
import re
import sys
import tempfile


SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
CONTRACTS_DIR = SCRIPT_DIR.parents[1] / "contracts"
SCHEMA_PATH = CONTRACTS_DIR / "learning-schema.json"

_dest_override = os.environ.get("LOG_LEARNING_DEST")
LEARNINGS_DIR = pathlib.Path(_dest_override) if _dest_override else SCRIPT_DIR.parents[1] / "learnings"


APPLIED_QUOTE_MAX = 200
ISO_UTC = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?Z")


def _note_counts(before, added, removed):
    """Keep the status-counts state file beside the log current (shared/learning_counts.py). Never fails the write."""
    try:
        shared = str(SCRIPT_DIR.parent / "shared")
        if shared not in sys.path:
            sys.path.insert(0, shared)
        import learning_counts
        learning_counts.note_write(LEARNINGS_DIR, before, added=added, removed=removed)
    except Exception:  # noqa: BLE001 - derived data; the next reader rebuilds it
        pass


def _get_enum(field):
    """Extract allowed values for a schema property."""
    try:
        schema = json.loads(SCHEMA_PATH.read_text())
    except Exception as e:
        print(f"ERROR: could not load learning-schema.json: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        return schema["properties"][field]["enum"]
    except (KeyError, TypeError) as e:
        print(f"ERROR: could not read {field} enum from schema: {e}", file=sys.stderr)
        sys.exit(1)


def _validate_entry(entry):
    """Validate a full entry against learning-schema.json; return list of error strings."""
    try:
        from jsonschema import Draft7Validator
    except ImportError as e:
        print(f"ERROR: jsonschema is required to validate updates: {e}", file=sys.stderr)
        sys.exit(1)
    try:
        schema = json.loads(SCHEMA_PATH.read_text())
    except Exception as e:
        print(f"ERROR: could not load learning-schema.json: {e}", file=sys.stderr)
        sys.exit(1)
    errors = []
    for err in sorted(Draft7Validator(schema).iter_errors(entry), key=lambda e: list(e.path)):
        where = ".".join(str(p) for p in err.path) or "(entry)"
        errors.append(f"{where}: {err.message}")
    return errors


def main():
    parser = argparse.ArgumentParser(
        description="Update status and/or target of an existing learning entry."
    )
    parser.add_argument("--id", dest="ids", action="append", default=[],
                        help="UUID of the learning entry to update. Repeat to apply the same update to several.")
    parser.add_argument("--retarget", dest="retargets", action="append", default=[], metavar="UUID=SLUG",
                        help="Set one entry's improves to SLUG (improves_type skill). Repeat for several entries, one write.")
    parser.add_argument("--status", help="New status value.")
    parser.add_argument("--improves", help="New target slug (retarget).")
    parser.add_argument("--improves-type", dest="improves_type", help="New target type.")
    parser.add_argument("--merged-sha", dest="merged_sha", help="Commit SHA at which the fix merged.")
    parser.add_argument("--reason", help="Why the learning was rejected (the user's close comment).")
    parser.add_argument("--escape-point", dest="escape_point",
                        help='JSON object {"path": "...", "section": "..."|null}.')
    parser.add_argument("--pr-url", dest="pr_url", help="URL of the lane PR that resolved the learning.")
    parser.add_argument("--applied-quote", dest="applied_quote",
                        help="Short single-line verbatim quote of the text an apply added (max 200 characters).")
    parser.add_argument("--applied-at", dest="applied_at",
                        help="ISO 8601 UTC time the learning moved to applied, e.g. 2026-11-17T18:30:00Z.")
    parser.add_argument("--triaged-at", dest="triaged_at",
                        help="ISO 8601 UTC time the learning was last triaged, e.g. 2026-11-17T18:30:00Z.")
    parser.add_argument("--confidence", help="New confidence value: confirmed or candidate.")
    parser.add_argument("--correction-kind", dest="correction_kind", help="Kind of mistake corrected, or unsorted.")
    parser.add_argument("--process-close", dest="process_close", action="store_true",
                        help="Mark the PR as closed for a process reason (excluded from lane rates).")
    parser.add_argument("--no-process-close", dest="no_process_close", action="store_true",
                        help="Clear a stale pr_process_close flag (the PR was not a process close).")
    parser.add_argument("--requirements", help="JSON array of {requirement_id, text, source_quote}. Written once per row.")
    parser.add_argument("--requirements-source", dest="requirements_source", choices=["fix", "lesson"],
                        help="Which field of the row the requirements were split from.")
    parser.add_argument("--force-requirements", dest="force_requirements", action="store_true",
                        help="Allow --requirements to replace requirements the row already has.")
    args = parser.parse_args()

    if args.process_close and args.no_process_close:
        print("ERROR: --process-close and --no-process-close are mutually exclusive", file=sys.stderr)
        sys.exit(1)

    if not args.ids and not args.retargets:
        parser.error("the following arguments are required: --id (or --retarget)")

    per_id_updates = {}
    for pair in args.retargets:
        target_id, sep, slug = pair.partition("=")
        target_id, slug = target_id.strip(), slug.strip()
        if not sep or not target_id or not slug:
            print(f"ERROR: --retarget must be <uuid>=<slug>, got '{pair}'", file=sys.stderr)
            sys.exit(1)
        if not re.match(r"^[a-z0-9][a-z0-9._-]*$", slug) or ".." in slug:
            print(f"ERROR: invalid improves '{slug}'. Must match ^[a-z0-9][a-z0-9._-]*$ and not contain '..'", file=sys.stderr)
            sys.exit(1)
        if target_id in per_id_updates and per_id_updates[target_id]["improves"] != slug:
            print(f"ERROR: --retarget names {target_id} with two different slugs", file=sys.stderr)
            sys.exit(1)
        per_id_updates[target_id] = {"improves": slug, "improves_type": "skill"}

    entry_ids = []
    for raw in args.ids + list(per_id_updates):
        if not raw.strip():
            print("ERROR: --id must be a non-empty string", file=sys.stderr)
            sys.exit(1)
        if raw.strip() not in entry_ids:
            entry_ids.append(raw.strip())

    updates = {}
    for field, value in (
        ("status", args.status),
        ("improves", args.improves),
        ("improves_type", args.improves_type),
        ("merged_sha", args.merged_sha),
        ("reason", args.reason),
        ("pr_url", args.pr_url),
        ("applied_quote", args.applied_quote),
        ("applied_at", args.applied_at),
        ("triaged_at", args.triaged_at),
        ("confidence", args.confidence),
        ("correction_kind", args.correction_kind),
    ):
        if value is None:
            continue
        value = value.strip()
        if not value:
            print(f"ERROR: --{field.replace('_', '-')} must be non-empty", file=sys.stderr)
            sys.exit(1)
        if field == "improves" and (not re.match(r"^[a-z0-9][a-z0-9._-]*$", value) or ".." in value):
            print(f"ERROR: invalid improves '{value}'. Must match ^[a-z0-9][a-z0-9._-]*$ and not contain '..'", file=sys.stderr)
            sys.exit(1)
        if field == "applied_quote" and (len(value) > APPLIED_QUOTE_MAX or re.search(r"[\r\n]", value)):
            print(f"ERROR: invalid applied-quote: must be one line of at most {APPLIED_QUOTE_MAX} characters", file=sys.stderr)
            sys.exit(1)
        if field in ("applied_at", "triaged_at") and not ISO_UTC.fullmatch(value):
            print(f"ERROR: invalid {field.replace('_', '-')} '{value}': must be ISO 8601 UTC like 2026-11-17T18:30:00Z", file=sys.stderr)
            sys.exit(1)
        if field in ("improves_type", "confidence", "correction_kind"):
            allowed = _get_enum(field)
            if value not in allowed:
                print(
                    f"ERROR: invalid {field} '{value}'. Must be one of: {', '.join(allowed)}",
                    file=sys.stderr,
                )
                sys.exit(1)
        updates[field] = value

    if args.escape_point is not None:
        try:
            updates["escape_point"] = json.loads(args.escape_point)
        except json.JSONDecodeError as e:
            print(f"ERROR: --escape-point is not valid JSON: {e}", file=sys.stderr)
            sys.exit(1)

    if args.requirements is not None:
        try:
            reqs = json.loads(args.requirements)
        except json.JSONDecodeError as e:
            print(f"ERROR: --requirements is not valid JSON: {e}", file=sys.stderr)
            sys.exit(1)
        ids = [r.get("requirement_id") for r in reqs if isinstance(r, dict)] if isinstance(reqs, list) else []
        dupes = sorted({i for i in ids if ids.count(i) > 1}, key=str)
        if dupes:
            print(f"ERROR: duplicate requirement_id in --requirements: {', '.join(map(str, dupes))}", file=sys.stderr)
            sys.exit(1)
        if not args.requirements_source:
            print("ERROR: --requirements needs --requirements-source fix|lesson", file=sys.stderr)
            sys.exit(1)
        updates["requirements"] = reqs
        updates["requirements_source"] = args.requirements_source
        updates["schema_version"] = "3"
    elif args.requirements_source or args.force_requirements:
        print("ERROR: --requirements-source and --force-requirements only apply with --requirements", file=sys.stderr)
        sys.exit(1)

    # Fields removed from the entry. A learning reset to captured starts over, so a flag from its earlier PR goes.
    removals = set()
    if args.process_close:
        updates["pr_process_close"] = True
    elif args.no_process_close or updates.get("status") == "captured":
        removals.add("pr_process_close")
    if updates.get("status") == "captured" and "applied_quote" not in updates:
        removals.add("applied_quote")
    if updates.get("status") == "captured" and "applied_at" not in updates:
        removals.add("applied_at")

    if not updates and not per_id_updates and not args.no_process_close:
        print("ERROR: pass at least one of --status, --improves, --improves-type, --merged-sha, --reason, --escape-point, --pr-url, --applied-quote, --applied-at, --triaged-at, --confidence, --correction-kind, --process-close, --no-process-close, --requirements, --retarget", file=sys.stderr)
        sys.exit(1)

    # Locate the JSONL file
    jsonl_path = LEARNINGS_DIR / "unified-learnings.jsonl"
    if not jsonl_path.exists():
        print(f"ERROR: learnings file not found: {jsonl_path}", file=sys.stderr)
        sys.exit(1)

    # Read + lock + find + rewrite atomically
    try:
        with open(jsonl_path, "r+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                before_stat = os.fstat(fh.fileno())
                lines = fh.readlines()

                updated_lines = []
                found = set()
                counts_removed, counts_added = [], []
                for line in lines:
                    stripped = line.rstrip("\n")
                    if not stripped:
                        updated_lines.append(line)
                        continue
                    try:
                        entry = json.loads(stripped)
                    except json.JSONDecodeError:
                        # Preserve malformed lines unchanged
                        updated_lines.append(line)
                        continue

                    if entry.get("id") in entry_ids:
                        entry_id = entry["id"]
                        if entry_id in found:
                            print(
                                f"ERROR: duplicate entry with id={entry_id}; file may be corrupt",
                                file=sys.stderr,
                            )
                            sys.exit(1)
                        if "requirements" in updates and "requirements" in entry and not args.force_requirements:
                            print(
                                f"ERROR: entry id={entry_id} already has requirements; "
                                f"pass --force-requirements to overwrite (nothing written)",
                                file=sys.stderr,
                            )
                            sys.exit(1)
                        counts_removed.append(dict(entry))
                        entry.update(updates)
                        entry.update(per_id_updates.get(entry_id, {}))
                        for field in removals:
                            entry.pop(field, None)
                        problems = _validate_entry(entry)
                        if problems:
                            print(
                                f"ERROR: update would make entry id={entry_id} invalid "
                                f"against learning-schema.json (nothing written):\n  "
                                + "\n  ".join(problems),
                                file=sys.stderr,
                            )
                            sys.exit(1)
                        found.add(entry_id)
                        counts_added.append(dict(entry))
                        updated_lines.append(
                            json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n"
                        )
                    else:
                        updated_lines.append(line)

                missing = [i for i in entry_ids if i not in found]
                if missing:
                    print(
                        f"ERROR: no entry with id={', '.join(missing)} found in {jsonl_path}",
                        file=sys.stderr,
                    )
                    sys.exit(1)

                # Write to a temp file in the same directory, then replace
                tmp_fd, tmp_path = tempfile.mkstemp(
                    dir=LEARNINGS_DIR, prefix=".update-learning-tmp-", suffix=".jsonl"
                )
                try:
                    with os.fdopen(tmp_fd, "w", encoding="utf-8") as tmp_fh:
                        tmp_fh.writelines(updated_lines)
                        tmp_fh.flush()
                        os.fsync(tmp_fh.fileno())
                    os.replace(tmp_path, jsonl_path)
                    _note_counts([before_stat.st_size, before_stat.st_mtime_ns], counts_added, counts_removed)
                except Exception:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                    raise

            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    except OSError as e:
        print(f"ERROR: could not update {jsonl_path}: {e}", file=sys.stderr)
        sys.exit(1)

    changes = ", ".join([f"{k} -> {v}" for k, v in updates.items()]
                        + [f"{i} improves -> {u['improves']}" for i, u in per_id_updates.items()]
                        + [f"{k} cleared" for k in sorted(removals)])
    print(f"OK: updated entry id={', '.join(entry_ids)} {changes} in {jsonl_path}")


if __name__ == "__main__":
    main()
