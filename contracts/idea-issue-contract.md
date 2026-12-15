# idea-issue Contract

**Schema:** `idea-issue-schema.json` (JSON Schema draft-07)

An idea is a quick note (label idea or fix) made mid-work and filed as a GitHub issue. The idea is first written as an `idea-issue` JSON document, validated, then rendered into a fixed four-section markdown issue body. Validation and rendering are one step: `scripts/idea/validate-idea.py`.

**Producers:** idea entry points (the capture-idea skill and the hotkey launcher) that gather the fields from the user.
**Consumers:** `scripts/idea/validate-idea.py` (validator and renderer), and the code that files the rendered body as a GitHub issue.

---

## Field reference

| Field | Type | Required | Description |
|---|---|---|---|
| `title` | string | Yes | Issue title. Must contain a non-whitespace character. |
| `label` | `"idea"` \| `"fix"` | Yes | Issue label. |
| `sealed` | boolean | Yes | `true` for an idea that must carry no location or session context. |
| `what` | string | Yes | What the idea is. 1 to 3 lines. |
| `why` | string | Yes | Why it matters, or what triggered it. |
| `where` | string | No | Where it applies. Must be empty or absent when `sealed` is `true`. |
| `session` | string | No | Session reference. Must be empty or absent when `sealed` is `true`. |

`additionalProperties` is `false`. Unknown fields are rejected.

---

## Sealed invariant

The schema rejects a sealed idea that has a non-empty `where` or `session` (`if sealed == true then where.maxLength == 0 and session.maxLength == 0`). The validator reports this as a plain error naming the offending field.

---

## Rendered body

The validator prints the issue body to stdout. The body has four sections in fixed order:

```
## What
<what>

## Why / trigger
<why>

## Where
<where>

## Session
<session>
```

An unsealed idea renders all four sections. An empty `where` or `session` renders as `n/a`. A sealed idea renders only `What` and `Why / trigger`; the `Where` and `Session` sections are dropped.

---

## Validator usage

```bash
python3 ~/.dotfiles/claude-code-shared/scripts/idea/validate-idea.py <idea.json | ->
```

- Exit 0: valid. Rendered markdown body on stdout.
- Exit 1: invalid, or unreadable input. Errors on stderr, nothing on stdout.

The schema can also be checked with the shared validator, which validates the embedded `examples[]`:

```bash
bash ~/.dotfiles/claude-code-shared/scripts/shared/validate-schema.sh \
  ~/.dotfiles/claude-code-shared/contracts/idea-issue-schema.json
```
