#!/usr/bin/env python3
"""check_seed.py - gate a seed before slicing.

Validates a seed against contracts/seed-schema.json, then reads its status.

Exit codes:
  0  seed is valid and status is ready (prints the seed's slug)
  1  schema failure or unreadable seed (validator stderr passed through verbatim)
  2  seed is a draft (prints every open thread plus a resolve hint)
"""

import argparse
import json
import pathlib
import subprocess
import sys

SHARED = pathlib.Path(__file__).resolve().parents[2]
VALIDATOR = SHARED / "scripts" / "shared" / "validate-schema.sh"
SCHEMA = SHARED / "contracts" / "seed-schema.json"


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="check_seed.py",
        description="Validate a seed and refuse draft seeds, listing their open threads.",
        epilog="Exit codes: 0 ready (prints slug), 1 schema failure, 2 draft seed.",
    )
    parser.add_argument("seed_path", help="path to the seed JSON file")
    args = parser.parse_args(argv)

    seed_path = pathlib.Path(args.seed_path)
    result = subprocess.run(
        [str(VALIDATOR), "--instance", str(SCHEMA), str(seed_path)],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        if not result.stderr:
            sys.stderr.write(result.stdout)
        return 1

    seed = json.loads(seed_path.read_text())
    if seed["status"] == "ready":
        print(seed["slug"])
        return 0

    print(f"Seed '{seed['slug']}' is a draft. Open threads:")
    for thread in seed["open_threads"]:
        print(f"- {thread['id']}: {thread['text']}")
    print(f"Resolve them with /grill-me {seed_path}, then /to-seed again.")
    return 2


if __name__ == "__main__":
    sys.exit(main())
