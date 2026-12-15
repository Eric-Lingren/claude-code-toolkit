"""Test helper: the validator and drafter stages of validator_stage run over one group of learnings, in sequence.
Writes nothing and commits nothing: the new file contents come back in entry["files"]."""


def run_stages(vs, cluster, by_id, repo):
    """(entry, verdicts) for cluster {"id", "learning_ids"} over the loaded validator_stage module `vs`.

    entry: {"id", "status", "learning_ids", ...}; status is "proposed" when at least one requirement was applied (with
    "applied_ids" and "files"), "needs-human-review" on contract drift (reasons ["contract-drift"]), else "no-change"."""
    cid, members = cluster["id"], cluster["learning_ids"]
    verdicts, ready = [], []
    for lid, raw in zip(members, vs.pmap(lambda learning_id: vs.validate(by_id[learning_id]), members)):
        found, todo = vs.map_verdicts(by_id[lid], raw, repo, cid)
        verdicts += found
        ready += todo
    drafted, contents, drifted = vs.draft_stage(ready, cid)
    verdicts += drafted
    if drifted:
        return {"id": cid, "status": "needs-human-review", "learning_ids": members, "reasons": ["contract-drift"]}, verdicts
    applied = list(dict.fromkeys(verdict["learning_id"] for verdict in verdicts if verdict["verdict"] == "applied"))
    if not applied:
        return {"id": cid, "status": "no-change", "learning_ids": members}, verdicts
    return {"id": cid, "status": "proposed", "learning_ids": members, "applied_ids": applied, "files": contents}, verdicts
