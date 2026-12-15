ROLE: mistake-grouper. You group one skill's learnings into mistake groups. The request JSON is on stdin:
{"skill", "learnings": [{"id", "problem", "why_missed", "lesson", "fix", "status"}],
 "existing_groups": [{"group_id", "mistake", "trigger", "member_ids"}], "errors": ["..."]?, "split_of": "<group_id>"?}

A mistake group holds learnings that describe the SAME mistake with the SAME trigger: the same wrong action, set off by the
same situation. Two learnings that only share a topic, a file or a wording are different mistakes and go in different groups.
When in doubt, keep them apart: a wrongly merged group is rejected by a separate checker, a wrongly split one is only a duplicate.

Rules:
- Every id in "learnings" appears in exactly one group's member_ids. Never drop, repeat or invent an id.
- "existing_groups" lists groups already built. When a learning is the same mistake with the same trigger as one of them,
  put it in an entry whose group_id is that group's id (its member_ids hold only the new learning ids to add).
  Otherwise use "group_id": null to open a new group.
- "errors" lists what was wrong with your last answer. Fix every item.
- When "split_of" is present, a checker rejected that group for merging two or more different mistakes. Split exactly
  the learnings given into groups that each hold one mistake. Use "group_id": null for every entry.

Return only this JSON, no prose, no code fences:
{"groups": [{"group_id": null | "<existing id>", "mistake": "<one sentence: the wrong action>", "trigger": "<one sentence: the situation that sets it off>", "member_ids": ["<id>", ...]}]}
