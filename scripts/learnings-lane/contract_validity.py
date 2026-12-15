#!/usr/bin/env python3
"""contract_validity.py: scripted json_schema validity checks for contract-format skills.

Usage: contract_validity.py SKILL OUTPUT_FILE
  Exit 0 when OUTPUT_FILE matches SKILL's contract schema, 1 when not, 2 on a usage or config error.

What: contract_skills.json (this directory) maps each contract-format skill to its schema path, relative to
  claude-code-shared/. validity_check(skill) builds the check {"kind": "json_schema", "schema": ...} for it, and
  check_output(skill, output) runs it through the benchmark scorer's run_check. A script decides; no judge is involved.
  Validity applies to a listed skill whatever its validity correction count (see eval_eligibility.kinds_applying).
Who: the learnings lane benchmark path (benchmark builder, scorer).
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHARED = HERE.parent.parent
CONFIG_FILE = HERE / "contract_skills.json"
CHECKS_MODULE = SHARED / "skills" / "improve-skill-benchmarks" / "scripts" / "eval_checks.py"

sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))


def load_contract_skills(path=CONFIG_FILE):
    """{skill: schema path relative to claude-code-shared/}."""
    return dict(json.loads(Path(path).read_text())["skills"])


def schema_path(skill, contract_skills=None):
    contract_skills = load_contract_skills() if contract_skills is None else contract_skills
    if skill not in contract_skills:
        raise KeyError(f"{skill} is not a contract-format skill")
    return SHARED / contract_skills[skill]


# The scorer refuses patterns with a nested quantifier. The contracts' slug pattern has one (safe in practice, since
# the hyphen separates the repeats), so the check swaps in an equivalent pattern without one. Contract files stay as is.
PATTERN_REWRITES = {
    "^[a-z0-9]+(-[a-z0-9]+)*$": "^(?!.*--)(?!.*-$)[a-z0-9][a-z0-9-]*$",
}


def _inline_refs(node, base_dir):
    """Replace cross-file refs like "provenance-schema#/$defs/producer" with the def itself.

    The scorer refuses non-local $refs, so each is resolved here from the sibling contract file."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and not ref.startswith("#"):
            name, _, pointer = ref.partition("#")
            target = json.loads((base_dir / f"{name}.json").read_text())
            for part in [p for p in pointer.split("/") if p]:
                target = target[part]
            return _inline_refs(target, base_dir)
        return {k: PATTERN_REWRITES.get(v, v) if k == "pattern" and isinstance(v, str) else _inline_refs(v, base_dir)
                for k, v in node.items()}
    if isinstance(node, list):
        return [_inline_refs(v, base_dir) for v in node]
    return node


def validity_check(skill, contract_skills=None):
    """The json_schema check for `skill`, with cross-file refs inlined."""
    path = schema_path(skill, contract_skills)
    return {"kind": "json_schema", "schema": _inline_refs(json.loads(path.read_text()), path.parent)}


def check_output(skill, output, contract_skills=None):
    """Score `output` (text) against the skill's contract schema. Returns run_check's verdict."""
    checks = load_module("eval_checks_validity", CHECKS_MODULE)
    return checks.run_check(validity_check(skill, contract_skills), output)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        verdict = check_output(argv[0], Path(argv[1]).read_text())
    except (KeyError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(verdict))
    return 0 if verdict["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
