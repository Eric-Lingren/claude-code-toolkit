#!/usr/bin/env python3
"""mistake_grouping.py: learnings-lane step that groups an eligible skill's learnings into mistake groups.

What: group_skill(skill, rows, grouper, checker, existing_groups=None, events=None) turns one skill's learnings into
  mistake groups (same mistake, same trigger), one future test case per group. Rows are dicts with id, status, problem,
  why_missed, lesson, fix.
  - status invalid: dropped (listed in result["dropped"], never sent to a model, never in a group).
  - status stale: kept as a regression case. It is grouped like any other row; the group lists it in stale_ids and
    carries regression_only true when every member is stale.
  - existing_groups: groups built on an earlier run. Rows already in one are not sent again. The grouper sees the
    existing groups and puts a new capture that matches one into it (a join): no new group, so no new test case.
  - grouper(request) returns {"groups": [{group_id, mistake, trigger, member_ids}]}. The script checks the shape and
    that every sent id appears exactly once (MISTAKE_GROUP_ATTEMPTS tries, errors fed back, then MistakeGroupingError).
  - checker(request) is a separate model that never sees the grouper's reasoning. It returns {"ok", "reason",
    "different"} and rules only on whether a group merges two different mistakes. Only ok true accepts; anything
    else, a malformed verdict included, is a rejection. A group of one member needs no check. New groups and groups
    that gained a member are checked; untouched existing groups are not.
  - A rejected group is split: the grouper is asked to split exactly its members, and every resulting group is
    checked again before it is accepted (up to MISTAKE_SPLIT_ROUNDS). A split that makes no progress, or rounds
    running out, falls back to one group per learning, so a group the checker rejected is never emitted.
  - A group that was split keeps its id on the part holding the most of its earlier members; other parts are new.
  - Every group lists all its member ids, in input order. New ids are MG-NNN after the highest existing one.
  summary_view(result) is the one-summary view for the per-skill y/n review: a header, then one line per group
  (id, size, mistake, trigger, one example problem, preferring a non-stale member).
  make_agents() builds the two shell agents (claude -p) from the prompt files; tests inject stubs instead.
  Prompts: mistake_grouper_prompt.md and mistake_checker_prompt.md next to this file (agent:
  agents/learning/learnings-mistake-checker.md). Models: config MISTAKE_GROUPER_MODEL and MISTAKE_CHECKER_MODEL.
CLI: none.
"""
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", HERE / "config.py")
requirement_split = load_module("requirement_split", HERE / "requirement_split.py")
validator_stage = load_module("validator_stage", HERE / "validator_stage.py")

GROUPER_PROMPT = HERE / "mistake_grouper_prompt.md"
CHECKER_PROMPT = HERE / "mistake_checker_prompt.md"
GROUP_ATTEMPTS = config.MISTAKE_GROUP_ATTEMPTS
SPLIT_ROUNDS = config.MISTAKE_SPLIT_ROUNDS
ID_PREFIX = "MG-"
ROW_FIELDS = ("id", "problem", "why_missed", "lesson", "fix", "status")


class MistakeGroupingError(RuntimeError):
    """The grouper never produced a valid grouping."""


def role_agent(prompt_file, model):
    """Agent callable for a prompt file next to this script; the request JSON goes on stdin."""
    return validator_stage.shell_agent(shlex.join(
        [validator_stage.claude_bin(), "-p", Path(prompt_file).read_text(), "--model", model,
         *config.CLAUDE_RESTRICT_ARGS, *validator_stage.cost_args()]))


def make_agents():
    """(grouper, checker) backed by claude -p with the pinned models."""
    return (role_agent(GROUPER_PROMPT, config.MISTAKE_GROUPER_MODEL),
            role_agent(CHECKER_PROMPT, config.MISTAKE_CHECKER_MODEL))


def views(rows_by_id, ids):
    """Request form of the rows for ids. A member with no row passed in cannot be judged: that is an error, not a pass."""
    missing = [i for i in ids if i not in rows_by_id]
    if missing:
        raise MistakeGroupingError(f"no row text for member ids {missing}")
    return [{k: rows_by_id[i].get(k) for k in ROW_FIELDS} for i in ids]


def shape_errors(out, sent_ids, existing_ids, split):
    """Why a grouper answer is unusable: shape, exact id coverage, group_id rules. [] when it is fine."""
    groups = out.get("groups") if isinstance(out, dict) else None
    if not isinstance(groups, list) or not groups:
        return ["groups must be a non-empty list"]
    errs, seen = [], []
    for n, g in enumerate(groups):
        if not isinstance(g, dict) or set(g) != {"group_id", "mistake", "trigger", "member_ids"}:
            errs.append(f"groups[{n}] must have exactly group_id, mistake, trigger, member_ids")
            continue
        for k in ("mistake", "trigger"):
            if not isinstance(g[k], str) or not g[k].strip():
                errs.append(f"groups[{n}].{k} missing or empty")
        gid = g["group_id"]
        if gid is not None and (split or gid not in existing_ids):
            errs.append(f"groups[{n}].group_id {gid!r} is not null or an existing group id" if not split
                        else f"groups[{n}].group_id must be null when splitting")
        ids = g["member_ids"]
        if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids):
            errs.append(f"groups[{n}].member_ids must be a non-empty list of ids")
            continue
        seen.extend(ids)
    if errs:
        return errs
    for i in sorted({i for i in seen if seen.count(i) > 1}):
        errs.append(f"id {i} is in more than one group or repeated")
    for i in sorted(set(seen) - set(sent_ids)):
        errs.append(f"id {i} was not in the request")
    for i in sorted(set(sent_ids) - set(seen)):
        errs.append(f"id {i} is in no group")
    return errs


def ask_grouper(grouper, request, sent_ids, existing_ids, split=False):
    """The grouper's groups for request, validated. Retries with errors fed back; raises MistakeGroupingError."""
    errs = []
    for _attempt in range(GROUP_ATTEMPTS):
        out = grouper(dict(request, errors=errs) if errs else request)
        errs = shape_errors(out, sent_ids, existing_ids, split)
        if not errs:
            return out["groups"]
    raise MistakeGroupingError("; ".join(errs))


def accepted(checker, skill, group, rows_by_id):
    """True only for an explicit ok true verdict. A single-member group cannot merge two mistakes."""
    if len(group["member_ids"]) < 2:
        return True
    verdict = checker({"skill": skill,
                       "group": {k: group.get(k) for k in ("group_id", "mistake", "trigger")},
                       "members": views(rows_by_id, group["member_ids"])})
    return isinstance(verdict, dict) and verdict.get("ok") is True


def singletons(group):
    prior = set(group.get("prior") or [])
    return [dict(mistake=group["mistake"], trigger=group["trigger"], group_id=None, member_ids=[i],
                 prior=[i] if i in prior else [], _from=group.get("group_id")) for i in group["member_ids"]]


def order_key(order):
    return lambda i: order.index(i) if i in order else len(order)


def settle(skill, group, grouper, checker, rows_by_id, order, events, round_no=0):
    """Accepted groups for one proposed group: itself when the checker accepts it, else its split, each part checked."""
    if accepted(checker, skill, group, rows_by_id):
        return [group]
    requirement_split.log_event(events, {"event": "mistake_group_rejected", "skill": skill,
                                         "group_id": group.get("group_id"), "member_ids": group["member_ids"]})
    if round_no >= SPLIT_ROUNDS:
        return singletons(group)
    members = group["member_ids"]
    try:
        parts = ask_grouper(grouper, {"skill": skill, "learnings": views(rows_by_id, members),
                                      "existing_groups": [], "split_of": group.get("group_id") or "unassigned"},
                            members, set(), split=True)
    except MistakeGroupingError:
        return singletons(group)  # a split the grouper cannot answer validly is a no-progress split, not a failed run
    if len(parts) < 2:
        return singletons(group)
    requirement_split.log_event(events, {"event": "mistake_group_split", "skill": skill,
                                         "group_id": group.get("group_id"), "parts": [p["member_ids"] for p in parts]})
    prior = set(group.get("prior") or [])
    out = []
    for p in parts:
        part = dict(p, member_ids=sorted(p["member_ids"], key=order_key(order)), group_id=None,
                    prior=[i for i in p["member_ids"] if i in prior], _from=group.get("group_id"))
        out.extend(settle(skill, part, grouper, checker, rows_by_id, order, events, round_no + 1))
    return out


def assign_ids(groups, existing_groups):
    """Give each group an id. A split group's id goes to the part holding most of its earlier members; the rest get new ids."""
    taken = {g["group_id"] for g in groups if g.get("group_id")}
    heirs = {}
    for g in groups:
        origin = g.get("_from")
        if origin and not g.get("group_id") and origin not in taken:
            best = heirs.get(origin)
            if best is None or len(g["prior"]) > len(best["prior"]):
                heirs[origin] = g
    for origin, g in heirs.items():
        if g["prior"]:
            g["group_id"] = origin
            taken.add(origin)
    top = max([int(x["group_id"][len(ID_PREFIX):]) for x in existing_groups if x["group_id"].startswith(ID_PREFIX)
               and x["group_id"][len(ID_PREFIX):].isdigit()] or [0])
    for g in groups:
        if not g.get("group_id"):
            top += 1
            g["group_id"] = f"{ID_PREFIX}{top:03d}"
    return groups


def group_skill(skill, rows, grouper, checker, existing_groups=None, events=None):
    """Group one skill's learnings. Returns {"skill", "groups", "dropped", "new_group_ids", "joined"}; see module doc."""
    existing = [dict(g, member_ids=list(g["member_ids"])) for g in existing_groups or []]
    order = [r["id"] for r in rows]
    rows_by_id = {r["id"]: r for r in rows}
    dropped = [{"id": r["id"], "status": "invalid"} for r in rows if r.get("status") == "invalid"]
    in_groups = {i for g in existing for i in g["member_ids"]}
    live = [r for r in rows if r.get("status") != "invalid"]
    new_ids = [r["id"] for r in live if r["id"] not in in_groups]
    existing_ids = {g["group_id"] for g in existing}
    by_id = {g["group_id"]: dict(g, prior=list(g["member_ids"]), _from=g["group_id"]) for g in existing}
    pending = []  # groups to check: new ones and existing ones that gained members
    if new_ids:
        proposed = ask_grouper(grouper, {"skill": skill, "learnings": views(rows_by_id, new_ids),
                                         "existing_groups": [{k: g[k] for k in ("group_id", "mistake", "trigger", "member_ids")}
                                                             for g in existing]},
                               new_ids, existing_ids)
        for p in proposed:
            if p["group_id"] is None:
                pending.append(dict(p, prior=[], _from=None))
                continue
            g = by_id[p["group_id"]]
            g["member_ids"] = g["member_ids"] + p["member_ids"]
            if all(g is not p for p in pending):
                pending.append(g)
    final = [g for g in by_id.values() if all(g is not p for p in pending)]
    for g in pending:
        g["member_ids"] = sorted(g["member_ids"], key=order_key(order))
        final.extend(settle(skill, g, grouper, checker, rows_by_id, order, events))
    assign_ids(final, existing)
    final.sort(key=lambda g: (g["group_id"] not in existing_ids, g["group_id"]))
    groups, joined = [], {}
    originals = {g["group_id"]: set(g["member_ids"]) for g in existing}
    for g in final:
        ids = g["member_ids"]
        stale = [i for i in ids if rows_by_id.get(i, {}).get("status") == "stale"]
        example_id = ([i for i in ids if i not in stale] or ids)[0]
        groups.append({"group_id": g["group_id"], "mistake": g["mistake"], "trigger": g["trigger"],
                       "member_ids": ids, "stale_ids": stale, "regression_only": len(stale) == len(ids),
                       "example": {"id": example_id, "problem": rows_by_id.get(example_id, {}).get("problem")}})
        added = [i for i in ids if g["group_id"] in originals and i not in originals[g["group_id"]]]
        if added:
            joined[g["group_id"]] = added
    new_group_ids = [g["group_id"] for g in groups if g["group_id"] not in existing_ids]
    for gid, added in joined.items():
        requirement_split.log_event(events, {"event": "mistake_group_joined", "skill": skill, "group_id": gid,
                                             "member_ids": added})
    return {"skill": skill, "groups": groups, "dropped": dropped, "new_group_ids": new_group_ids, "joined": joined}


def summary_view(result):
    """Header plus one line per group for the per-skill y/n review: id, size, mistake, trigger, one example."""
    groups = result["groups"]
    total = sum(len(g["member_ids"]) for g in groups)
    n_drop = len(result["dropped"])
    lines = [f"{result['skill']}: {len(groups)} groups from {total} learnings, {n_drop} dropped (invalid)"]
    for g in groups:
        ex = g["example"]
        tag = " [regression]" if g["regression_only"] else ""
        lines.append(f"{g['group_id']} size {len(g['member_ids'])}{tag}: {g['mistake']} | trigger: {g['trigger']} | "
                     f"example {ex['id']}: {ex['problem']}")
    return "\n".join(lines)
