#!/usr/bin/env python3
"""Assign a pile (fix, ask, ignore) to one PR review comment from its facts.

  rules.py --facts FACTS.json [--repo Org/Repo]

FACTS.json is a fact record: an object of fact name -> true | false | "unknown"
(names defined in contracts/pr-revise-rules-schema.json). A missing fact is unknown.
An optional "repo" key names the repo for the switch file (--repo overrides it).

Rules come from contracts/pr-revise-rules.json: first match wins in file order, no
match gives the default pile (ask). Unknown never satisfies a requirement, so an
unknown fact fails every fix and ignore rule. The per-repo switch file is applied
last: paused ignore_pile sends ignore to ask, paused auto_fix sends fix to ask.

Prints {"pile", "rule_id", "rules_version", "user_instruction"} on stdout.
user_instruction is true when the comment is the user's own instruction.

Exit codes: 0 ok, 1 invalid rules file, fact record or switch state, 2 bad arguments.
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import switch  # noqa: E402
import cli_kit  # noqa: E402  (watcher-core, on sys.path via config)

import jsonschema  # noqa: E402

CONTRACTS = os.path.join(HERE, "..", "..", "contracts")
RULES_FILE = os.path.join(CONTRACTS, "pr-revise-rules.json")
RULES_SCHEMA = os.path.join(CONTRACTS, "pr-revise-rules-schema.json")

UNKNOWN = "unknown"
IGNORE_PAUSED_RULE = "switch-ignore-pile-paused-ask"
FIX_PAUSED_RULE = "switch-auto-fix-paused-ask"


class RulesError(Exception):
    """Invalid rules file or fact record (exit 1)."""


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise RulesError(f"cannot read {path}: {e}")


def load_rules(path=RULES_FILE, schema_path=RULES_SCHEMA):
    rules = _load(path)
    try:
        jsonschema.validate(rules, _load(schema_path))
    except jsonschema.ValidationError as e:
        raise RulesError(f"{path} fails schema: {e.message}")
    return rules


def fact_names(schema_path=RULES_SCHEMA):
    return tuple(_load(schema_path)["definitions"]["fact_name"]["enum"])


def normalize_facts(record):
    """Return {fact: True|False|'unknown'} for every defined fact; reject bad values."""
    if not isinstance(record, dict):
        raise RulesError("fact record must be a JSON object")
    out = {}
    for name in fact_names():
        value = record.get(name, UNKNOWN)
        if value is not True and value is not False and value != UNKNOWN:
            raise RulesError(f"fact {name!r} must be true, false or \"unknown\", got {value!r}")
        out[name] = value
    return out


def assign(record, repo=None, rules=None):
    rules = rules or load_rules()
    facts = normalize_facts(record)
    pile, rule_id = rules["default_pile"], rules["default_rule_id"]
    for rule in rules["rules"]:
        # Identity check: the string "unknown" never matches a boolean requirement.
        if all(facts[k] is v for k, v in rule["requires"].items()):
            pile, rule_id = rule["pile"], rule["id"]
            break
    repo = repo or record.get("repo")
    if repo:
        switch._check_repo(repo)
        if pile == "ignore" and switch.get(repo, "ignore_pile") == switch.PAUSED:
            pile, rule_id = "ask", IGNORE_PAUSED_RULE
        elif pile == "fix" and switch.get(repo, "auto_fix") == switch.PAUSED:
            pile, rule_id = "ask", FIX_PAUSED_RULE
    return {
        "pile": pile,
        "rule_id": rule_id,
        "rules_version": rules["rules_version"],
        "user_instruction": facts["user_instruction"] is True,
    }


_Parser = cli_kit.make_parser_class(usage_on_error=False)


def main(argv=None):
    ap = _Parser(description=__doc__.splitlines()[0])
    ap.add_argument("--facts", required=True, help="fact-record JSON file ('-' for stdin)")
    ap.add_argument("--repo", help="Org/Repo for the switch file (default: record's repo)")
    args = ap.parse_args(argv)
    try:
        if args.facts == "-":
            try:
                record = json.load(sys.stdin)
            except ValueError as e:
                raise RulesError(f"cannot parse stdin: {e}")
        else:
            record = _load(args.facts)
        result = assign(record, repo=args.repo)
    except (RulesError, switch.StateError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except switch.SwitchError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
