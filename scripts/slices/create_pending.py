#!/usr/bin/env python3
"""create_pending.py - create tickets for pending slices through the GitHub script.

  create_pending.py SLICES_FILE --repo Org/Repo [--seed F] [--criteria F] [--parent ID]
  create_pending.py SLICES_FILE --dry-run [--seed F] [--criteria F] [--parent ID]
  create_pending.py SLICES_FILE --next-wave --team TEAM [--seed F] [--criteria F] [--parent ID]

--dry-run prints the create request of every pending slice and writes nothing.
Blockers not yet ticketed show as slice ids.
--next-wave is for Linear, where an agent makes the call. It prints
{"requests": [{slice, team, request}]} for the pending slices whose blockers are
all ticketed, and writes nothing. Record each URL with slices_file.py
set-ticket-url, then run it again until requests is empty.

Walks the dependency waves from deps.py. For each slice that slices_file.py
pending lists (no ticket_url), builds a create request with ticket_request.py,
runs tickets-github.sh, and writes the URL back with slices_file.py
set-ticket-url (which re-validates). A write-back failure stops the run with
exit 3 and is fixed in the file; it never re-creates tickets, since slices with
a ticket_url are skipped on every run. Exit 1 on an adapter failure.
"""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ticket_ids import ticket_id  # noqa: E402
from ticket_request import build_request  # noqa: E402


def run_script(script, *args, stdin=None):
    return subprocess.run([sys.executable, str(HERE / script), *map(str, args)],
                          capture_output=True, text=True, input=stdin)


def load_json(path):
    return json.loads(Path(path).read_text()) if path else None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file")
    parser.add_argument("--repo")
    parser.add_argument("--team")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--next-wave", action="store_true")
    parser.add_argument("--seed")
    parser.add_argument("--criteria")
    parser.add_argument("--parent")
    args = parser.parse_args(argv)
    if args.next_wave and not args.team:
        parser.error("--next-wave needs --team")
    if not (args.next_wave or args.dry_run or args.repo):
        parser.error("--repo is required to create tickets")

    doc = load_json(args.file)
    seed, shares = load_json(args.seed), load_json(args.criteria)
    result = run_script("deps.py", stdin=json.dumps(doc["slices"]))
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        return 1
    waves = json.loads(result.stdout)["waves"]
    pending = set(run_script("slices_file.py", "pending", args.file).stdout.split())
    ids = {item["id"]: ticket_id(item["ticket_url"], item["id"]).lstrip("#")
           for item in doc["slices"] if item.get("ticket_url")}
    depends_on = {item["id"]: item["depends_on"] for item in doc["slices"]}
    requests = []

    with tempfile.TemporaryDirectory() as tmp:
        for wave in waves:
            for slice_id in wave:
                if slice_id not in pending:
                    continue
                if args.next_wave and any(dep in pending for dep in depends_on[slice_id]):
                    continue
                request = build_request(doc, slice_id, seed=seed, shares=shares,
                                        parent=args.parent, ids=ids)
                if args.dry_run or args.next_wave:
                    requests.append({"slice": slice_id, "team": args.team, "request": request})
                    continue
                request_path = Path(tmp) / f"{slice_id}.json"
                request_path.write_text(json.dumps(request, ensure_ascii=False))
                adapter_proc = subprocess.run(
                    ["bash", str(HERE / "tickets-github.sh"), str(request_path), "--repo", args.repo],
                    capture_output=True, text=True)
                if adapter_proc.returncode != 0:
                    sys.stderr.write(f"{slice_id}: adapter failed: "
                                     f"{adapter_proc.stdout}{adapter_proc.stderr}")
                    return 1
                created = json.loads(adapter_proc.stdout)
                ids[slice_id] = str(created["ticket_id"])
                write_proc = run_script("slices_file.py", "set-ticket-url", args.file,
                                        "--slice", slice_id, "--url", created["url"])
                if write_proc.returncode != 0:
                    sys.stderr.write(f"{slice_id}: ticket created ({created['url']}) but write-back "
                                     f"failed; fix the file, do not re-create.\n{write_proc.stderr}")
                    return 3
                print(f"{slice_id} {created['url']}")
    if args.dry_run or args.next_wave:
        print(json.dumps({"requests": requests}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
