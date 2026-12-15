#!/usr/bin/env python3
"""Dependency analysis for a slice plan.

Input: JSON, either a list of slices or {"slices": [...]}, each slice {"id": str, "depends_on": [ids]}.
Read from the file given as the first argument, or from stdin when no argument (or "-") is given.

Output JSON on stdout:
  first_wave     ids of slices with no dependencies
  longest_chain  ordered ids of the longest dependency chain (dependency first)
  chain_warning  true when the longest chain is longer than 3 slices
  waves          topological groups: wave N holds slices whose deps all sit in earlier waves

An unknown dependency id or a dependency cycle prints a message naming the id or the cycle to
stderr and exits 1. Malformed input exits 2.
"""
import collections
import json
import sys

CHAIN_WARNING_LIMIT = 3


class PlanError(Exception):
    pass


def load_slices(raw):
    data = json.loads(raw)
    if isinstance(data, dict):
        data = data.get("slices")
    if not isinstance(data, list):
        raise ValueError("input must be a list of slices or an object with a 'slices' list")
    slices = []
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise ValueError("every slice needs a string 'id'")
        deps = item.get("depends_on") or []
        if not isinstance(deps, list) or not all(isinstance(dep, str) for dep in deps):
            raise ValueError(f"slice {item['id']}: 'depends_on' must be a list of ids")
        slices.append((item["id"], list(dict.fromkeys(deps))))
    counts = collections.Counter(slice_id for slice_id, _ in slices)
    dupes = sorted(slice_id for slice_id, count in counts.items() if count > 1)
    if dupes:
        raise ValueError(f"duplicate slice id: {', '.join(dupes)}")
    return slices


def find_cycle(deps):
    """Return one cycle as an ordered id list (first id repeated at the end), or None."""
    state = {}
    stack = []

    def visit(node):
        state[node] = 1
        stack.append(node)
        for dep in deps[node]:
            if state.get(dep) == 1:
                return stack[stack.index(dep):] + [dep]
            if dep not in state:
                found = visit(dep)
                if found:
                    return found
        stack.pop()
        state[node] = 2
        return None

    for node in deps:
        if node not in state:
            found = visit(node)
            if found:
                return found
    return None


def analyze(slices):
    deps = dict(slices)
    for slice_id, slice_deps in slices:
        for dep in slice_deps:
            if dep not in deps:
                raise PlanError(f"unknown slice id: {dep} (depended on by {slice_id})")
    cycle = find_cycle(deps)
    if cycle:
        raise PlanError("dependency cycle: " + " -> ".join(cycle))

    order = list(deps)
    level = {}

    def depth(node):
        if node not in level:
            level[node] = 1 + max((depth(dep) for dep in deps[node]), default=-1)
        return level[node]

    for slice_id in order:
        depth(slice_id)
    waves = [[slice_id for slice_id in order if level[slice_id] == wave_index]
             for wave_index in range(max(level.values(), default=-1) + 1)]
    position = {slice_id: index for index, slice_id in enumerate(order)}

    # Longest chain: walk back from the deepest slice via its deepest dependency (input order breaks ties).
    chain = []
    if waves:
        node = waves[-1][0]
        while True:
            chain.append(node)
            if not deps[node]:
                break
            node = max(deps[node], key=lambda dep: (level[dep], -position[dep]))
    chain.reverse()
    return {
        "first_wave": waves[0] if waves else [],
        "longest_chain": chain,
        "chain_warning": len(chain) > CHAIN_WARNING_LIMIT,
        "waves": waves,
    }


def main(argv):
    src = argv[1] if len(argv) > 1 else "-"
    try:
        raw = sys.stdin.read() if src == "-" else open(src, encoding="utf-8").read()
        slices = load_slices(raw)
    except (OSError, ValueError) as err:
        print(f"deps.py: {err}", file=sys.stderr)
        return 2
    try:
        result = analyze(slices)
    except PlanError as err:
        print(f"deps.py: {err}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
