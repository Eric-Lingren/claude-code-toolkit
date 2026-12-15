# Slice Ticket Contract

**Format name:** Slice ticket request and result (the shape every ticket adapter accepts and returns)
**Schemas:** `contracts/slice-ticket-request-schema.json`, `contracts/slice-ticket-result-schema.json`

## Producers and consumers

- `scripts/slices/ticket_request.py` builds `create` requests from a slices file.
- The GitHub adapter and the Linear adapter both accept the request shapes and return the result shape below, exactly. No extra or missing keys.

## Request ops

| op | Fields | Notes |
|---|---|---|
| `find_by_title` | `title` | Look up an existing ticket so reruns do not duplicate. |
| `create` | `title`, `body`, `parent` (id or `null`), `blocked_by` (ids, may be empty) | Creates a sub-ticket. |
| `stamp` | `ticket_id`, `line` | Replaces or appends one stamp line (`Size budget:` or `Sliced:`) in the ticket description. |

An invalid request (create without title, stamp without ticket id, unknown op) fails validation.

## Result

`{op, status, ticket_id, url, error}`. `status` is `created`, `updated`, `exists` or `failed`. `ticket_id`, `url` and `error` are strings or `null`; `error` is set when status is `failed`.

## Sub-ticket body

Sections: Why (1 to 2 sentences from the seed), Acceptance criteria (this slice's share), the `Size budget:` line, Out of scope (sibling ticket IDs), Links. The body never holds the seed path, slice spec JSON, scorer explanations or the kickoff prompt.

## Validation

```bash
bash ~/.dotfiles/claude-code-shared/scripts/shared/validate-schema.sh \
  --instance ~/.dotfiles/claude-code-shared/contracts/slice-ticket-request-schema.json <file-path>
```
