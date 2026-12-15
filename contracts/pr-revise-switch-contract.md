# pr-revise-switch Contract

**Schema:** `pr-revise-switch-schema.json` (JSON Schema draft-07)

A small per-repo state file that turns each piece of the pr-revise watcher on or off. The values live in this file, never in code or flags.

**Location:** `$PR_REVISE_WATCHER_HOME/switch.json`, default `~/.local/state/pr-revise-watcher/switch.json`. It is machine-local state and is not committed.

```json
{"example-org/example-repo": {"auto_fix": "on", "ignore_pile": "paused"}}
```

---

## Field reference

| Field | Type | Description |
|---|---|---|
| top-level key | `Org/Repo` string | Must match `^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`. |
| `auto_fix` | `"on"` \| `"paused"` | Applying confirmed fixes automatically. |
| `ignore_pile` | `"on"` \| `"paused"` | Collecting ignored feedback into the ignore pile. |

Unknown pieces, unknown values and malformed repo names fail validation (`additionalProperties: false`). The piece list and state list are defined in the schema only; the script reads them from there.

## Defaults

A missing repo entry, or a missing piece inside an entry, resolves to `"on"`. Every eligible repo therefore has all pieces on until something pauses one. Reading never creates the file.

## Write rules

| Writer | Command | May write | Requires |
|---|---|---|---|
| Safety monitor (or user) | `switch.py pause` | `"paused"` only | `--repo`, `--piece`, non-empty `--reason` |
| User | `switch.py resume` | `"on"` only | `--repo`, `--piece`, non-empty `--reason`, non-empty `--user-command` (the user's literal command) |

The pause path has no argument that selects a value, so it cannot write `"on"`. Turning a piece back on takes an explicit user command passed to `resume`. A pause or resume that changes nothing writes nothing and logs nothing.

## Change log

`$PR_REVISE_WATCHER_HOME/switch-log.jsonl`, append-only, one JSON object per change:

| Field | Description |
|---|---|
| `ts` | ISO 8601 timestamp with UTC offset, seconds precision. |
| `repo`, `piece` | What changed. |
| `from`, `to` | Previous and new state. |
| `actor` | `safety` or `user` for pauses; always `user` for resumes. |
| `reason` | Required, non-empty. |
| `command` | Resume only: the user command that authorised it. |

## CLI

`scripts/pr-revise-watcher/switch.py`:

- `get --repo R [--piece P]` — resolved state as JSON, or the bare value for one piece.
- `list` — resolved state of every repo in the file, as JSON.
- `pause --repo R --piece P --reason TEXT [--by safety|user]`
- `resume --repo R --piece P --reason TEXT --user-command TEXT`

Exit codes: 0 ok, 1 invalid or unreadable state file, 2 bad arguments.

## Producers

- `scripts/pr-revise-watcher/switch.py` (`pause`, `resume`) is the only writer.

## Consumers

- Every pr-revise watcher piece reads its own switch through `switch.py get` before acting.
- The safety monitor calls `switch.py pause`.
