#!/usr/bin/env python3
"""unit_kind.py - one rule for matching a learning's target to change-record units.

Change records name touched units as "<kind>:<name>" (skill:, agent:, contract:,
hook:, script:). A learning's `improves` is a bare name, and its `improves_type`
says which kind of artifact that name is. A unit matches only when both the kind
and the name agree, so `improves: debug` (type skill) does not match
`agent:debug` or `script:debug`.

improves_type -> unit kind: skill -> skill, agent -> agent, contract -> contract.
"process" (a resources/ file) and any missing or unknown type map to no kind and
never match: resources are not change-record units.

Library:  from unit_kind import unit_kind, touches_unit
"""

KIND_FOR_TYPE = {"skill": "skill", "agent": "agent", "contract": "contract"}


def unit_kind(improves_type):
    """Change-record unit kind for a learning's improves_type, or None when it has none."""
    return KIND_FOR_TYPE.get(improves_type) if isinstance(improves_type, str) else None


def touches_unit(units, name, improves_type):
    """True when `units` holds "<kind>:<name>" for the kind that fits improves_type."""
    kind = unit_kind(improves_type)
    if kind is None or not name:
        return False
    return f"{kind}:{name}" in [unit for unit in units or [] if isinstance(unit, str)]
