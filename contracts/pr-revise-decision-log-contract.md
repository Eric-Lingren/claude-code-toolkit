# pr-revise decision log contract

File: `<STATE_DIR>/decision-log.jsonl` (`config.DECISION_LOG`; `STATE_DIR` follows `PR_REVISE_WATCHER_HOME`).
Schema: `pr-revise-decision-log-schema.json`. Writer: `scripts/pr-revise-watcher/decision_log.py`.
Separate from `learnings/unified-learnings.jsonl`, which is written only through `scripts/learning/log-learning.py`.

## Rows

Decision row (`kind: decision`): one per comment per run. Fields: `pr` (owner/repo#n), `round`, `comment_id`,
`comment` (optional text), `pile` (fix|ask|ignore), `decision` (keep|drop|fix|decline), `override`,
`rule_id`, `rules_version`, `timestamp`. Rows are appended and fsynced one at a time, so a closed session
resumes by reading rows for (pr, round). Appending a row for a comment that already has one is a no-op.

Dropped-but-needed row (`kind: dropped_but_needed`): `pr`, `comment_id` (the new re-raised comment),
`of_comment_id` (the earlier comment whose Fix was dropped or declined), `timestamp`.

## Override mapping

`override` is derived, never trusted from the caller. The writer rejects a row whose `override` disagrees.

| Claude pile | User decision | Override |
|---|---|---|
| fix | drop, decline | yes |
| fix | keep, fix | no |
| ignore | fix, keep (keep as real work) | yes |
| ignore | drop, decline | no |
| ask | any | never |

An override row also becomes one learning through `log-learning.py` (a subprocess; the script path is
injectable). A non-override writes the row and no learning. The row is written first, so a failed learning
call leaves the row in place.

## Dropped-but-needed

A new comment whose thread history contains a comment with a decision row of pile fix and decision
drop or decline is a reviewer re-raising a rejected fix. It goes to Ask. `decision_log.mark_dropped_but_needed(repo, pr, comment, thread_history)`
detects and records it (once per comment). `usage/correction-rate.py` reports the count under `decision_log`.
