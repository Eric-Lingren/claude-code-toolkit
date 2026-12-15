#!/usr/bin/env python3
"""slices_file.py - build, validate and edit docs/slices/<seed-name>.json.

Subcommands:
  build --seed PATH --verdict one_pr|split --specs F --scores F --gates F
        [--parent F] [--out-dir DIR] [--generated-at TS]
      specs:  JSON list of slice specs (id, title, files, est_code_lines,
              est_test_lines, change, predicted_flags, depends_on, floor,
              first_wave, stack_recommended)
      scores: JSON object {slice_id: {complexity, explanation, review_flags}}
      gates:  JSON object {slice_id: {size_label, review_label, band,
              band_reason, flags[]}}
      parent: JSON {id, url, drafted} (optional; default null)
      Prints the output path. Validates before exiting.
  validate FILE         validate against slices-schema.json
  pending FILE          print slice ids with no ticket_url
  set-ticket-url FILE --slice S2 --url URL
  set-parent FILE --id ID --url URL [--drafted]

Exit non-zero on any failure. Writes are validated in a temp file and then moved
into place, so a failed or interrupted write leaves existing ticket_url values.
"""
import argparse
import datetime
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
VALIDATOR = HERE.parent / "shared" / "validate-schema.sh"
SCHEMA = HERE.parent.parent / "contracts" / "slices-schema.json"


def validate(path):
    result = subprocess.run(
        [str(VALIDATOR), "--instance", str(SCHEMA), str(path)],
        capture_output=True, text=True)
    if result.returncode != 0:
        sys.stderr.write(result.stderr or result.stdout)
        return False
    return True


def load(path):
    return json.loads(Path(path).read_text())


def write_validated(path, data):
    """Validate data in a temp file beside path, then move it into place.

    The live file is only ever replaced whole by valid content.
    """
    target = Path(path)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(
                "w", dir=target.parent, prefix=f".{target.name}.", suffix=".json",
                delete=False) as handle:
            temp = Path(handle.name)
            handle.write(json.dumps(data, indent=2) + "\n")
        temp.chmod(target.stat().st_mode & 0o777 if target.exists() else 0o644)
        if not validate(temp):
            return False
        os.replace(temp, target)
        return True
    except OSError as err:
        sys.stderr.write(f"cannot write {target}: {err}\n")
        return False
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def carry_tickets(old, new):
    """Copy ticket_url and parent_ticket from a previous build into the new one.

    A ticketed slice is matched by id and title. Any that no longer matches
    refuses the build, since dropping its URL would ticket the work twice.
    """
    by_key = {(item["id"], item["title"]): item for item in new["slices"]}
    lost = []
    for item in old.get("slices", []):
        if not item.get("ticket_url"):
            continue
        match = by_key.get((item["id"], item["title"]))
        if match is None:
            lost.append(f"{item['id']} {item['ticket_url']}")
        else:
            match["ticket_url"] = match["ticket_url"] or item["ticket_url"]
    if lost:
        sys.stderr.write("refusing to overwrite: ticketed slices changed id or title: "
                         + ", ".join(lost) + "\n")
        return False
    new["parent_ticket"] = new["parent_ticket"] or old.get("parent_ticket")
    return True


def cmd_build(args):
    specs = load(args.specs)
    scores = load(args.scores)
    gates = load(args.gates)
    parent = load(args.parent) if args.parent else None
    slices = []
    for spec in specs:
        slice_id = spec["id"]
        if slice_id not in scores or slice_id not in gates:
            sys.stderr.write(f"missing score or gate for {slice_id}\n")
            return 1
        gate_result = gates[slice_id]
        entry = dict(spec)
        entry["score"] = scores[slice_id]
        entry["flags"] = gate_result.get("flags", [])
        for key in ("size_label", "review_label", "band", "band_reason"):
            entry[key] = gate_result.get(key)
        entry["ticket_url"] = spec.get("ticket_url")
        slices.append(entry)
    data = {
        "schema_version": "1",
        "producer": "to-slices",
        "source_seed": args.seed,
        "generated_at": args.generated_at or datetime.datetime.now(
            datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "verdict": args.verdict,
        "parent_ticket": parent,
        "slices": slices,
    }
    out = Path(args.out_dir) / (Path(args.seed).stem + ".json")
    if out.exists() and not carry_tickets(load(out), data):
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    if not write_validated(out, data):
        return 1
    print(out)
    return 0


def cmd_validate(args):
    return 0 if validate(args.file) else 1


def cmd_pending(args):
    for item in load(args.file)["slices"]:
        if not item.get("ticket_url"):
            print(item["id"])
    return 0


def cmd_set_ticket_url(args):
    data = load(args.file)
    for item in data["slices"]:
        if item["id"] == args.slice:
            item["ticket_url"] = args.url
            return 0 if write_validated(args.file, data) else 1
    sys.stderr.write(f"no slice {args.slice}\n")
    return 1


def cmd_set_parent(args):
    data = load(args.file)
    data["parent_ticket"] = {"id": args.id, "url": args.url, "drafted": args.drafted}
    return 0 if write_validated(args.file, data) else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    build = commands.add_parser("build")
    build.add_argument("--seed", required=True)
    build.add_argument("--verdict", required=True, choices=["one_pr", "split"])
    build.add_argument("--specs", required=True)
    build.add_argument("--scores", required=True)
    build.add_argument("--gates", required=True)
    build.add_argument("--parent")
    build.add_argument("--out-dir", default="docs/slices")
    build.add_argument("--generated-at")
    build.set_defaults(fn=cmd_build)
    check = commands.add_parser("validate")
    check.add_argument("file")
    check.set_defaults(fn=cmd_validate)
    pending = commands.add_parser("pending")
    pending.add_argument("file")
    pending.set_defaults(fn=cmd_pending)
    ticket = commands.add_parser("set-ticket-url")
    ticket.add_argument("file")
    ticket.add_argument("--slice", required=True)
    ticket.add_argument("--url", required=True)
    ticket.set_defaults(fn=cmd_set_ticket_url)
    set_parent = commands.add_parser("set-parent")
    set_parent.add_argument("file")
    set_parent.add_argument("--id", required=True)
    set_parent.add_argument("--url", required=True)
    set_parent.add_argument("--drafted", action="store_true")
    set_parent.set_defaults(fn=cmd_set_parent)
    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
