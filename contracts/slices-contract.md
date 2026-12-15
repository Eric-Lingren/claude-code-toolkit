# Slices Contract

**Format name:** Slices file (verdict on one PR versus a split, plus per-slice detail)
**Schema:** `contracts/slices-schema.json` (schema_version: `"1"`)

## Producers

- `skills/to-slices/` — reads a seed and decides whether it ships as one PR or splits into slices

## Consumers

- Skills and scripts that turn slices into tickets or tasks, and reviewers who read the band per slice.

## Schema file

[slices-schema.json](slices-schema.json)

## Top-level fields

| Field | Notes |
|---|---|
| `schema_version` | Const `"1"`. Hard cutover: any other value fails validation. |
| `producer` | Const `"to-slices"`. |
| `source_seed` | Path of the seed the slices came from. |
| `generated_at` | ISO 8601 timestamp. |
| `verdict` | `one_pr` or `split`. |
| `parent_ticket` | `null`, or `{id, url, drafted}` where `drafted` is true when the ticket is a draft not yet filed. |
| `slices` | Non-empty array of slice objects. |

## Slice fields

- `id` (`S1`, `S2`, ...), `title`, `change` (2 to 4 sentences).
- `files[]`: `{path, kind}` with `kind` one of `new`, `modified`, `test`.
- `est_code_lines`, `est_test_lines`: non-negative integers.
- `predicted_flags[]`: flag names expected before scoring.
- `depends_on[]`: slice ids this slice depends on.
- `floor`: true when the slice cannot be split further.
- `first_wave`: true when the slice can start immediately.
- `stack_recommended`: `null`, or `{reason}` when stacking PRs is advised.
- `score`: `{complexity (1 to 10), explanation, review_flags[]}`.
- `flags[]`: `{name, source (path|scorer), waived}`.
- `size_label`, `review_label`: display labels.
- `band`: `green`, `yellow`, `red` or `blue`; `band_reason` explains it. `blue` is a floor slice with a blocking flag that is not already `red` by score or lines.
- `ticket_url`: string or `null`.

## Validation

```bash
bash ~/.dotfiles/claude-code-shared/scripts/shared/validate-schema.sh \
  --instance ~/.dotfiles/claude-code-shared/contracts/slices-schema.json <file-path>
```

Exit 0 = valid. Non-zero = stop and report stderr.
