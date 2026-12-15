# scores.json Schema

Append each run result to the `runs` array:

```json
{
  "runs": [
    {
      "timestamp": "<ISO 8601>",
      "iterations": "<count>",
      "exit_reason": "strong_score|plateau|max_iterations",
      "behavioral_score": 82,
      "structural_score": 60,
      "scores": [
        {
          "iteration": 1,
          "total_cells": 15,
          "average_score": 58,
          "cell_scores": [
            {
              "scenario": "...",
              "assertion": "...",
              "score": 100,
              "judge_scores": [100, 100, 0],
              "held_out": false,
              "reason": "null or failure reason"
            }
          ]
        }
      ],
      "structural_recommendations": [
        {
          "item": "token_weight",
          "pass": false,
          "detail": "5.2k tokens total, over 5k threshold. Extract examples to reduce by ~800 tokens."
        }
      ],
      "promotions": ["list of assertions promoted to SKILL.md"],
      "learnings_added": 3,
      "learnings_pruned": 1,
      "architecture": {
        "architecture_score": 71.4,
        "signals": {
          "A1": true,
          "A2": true,
          "A3": false,
          "A4": false,
          "A5": true,
          "A6": true,
          "A7": true
        },
        "recommendations": [
          {
            "signal": "A4",
            "finding": "Inline judge prompt encoding a reusable role",
            "location": "skills/improve-skill-benchmarks/SKILL.md:127",
            "recommendation": "Extract to agents/skill-judge.md",
            "proposed_agent": "skill-judge",
            "consumers": ["improve-skill-benchmarks"],
            "benefit": "Reusable agent; inline prompt eliminated.",
            "effort": "medium",
            "lifecycle": "NEW"
          }
        ]
      }
    }
  ]
}
```

## Judge cells and held-out cells

A judged cell is a pass/fail vote: each entry of `judge_scores` is 100 (pass) or 0 (fail), 3 per cell, and 2 of 3 decides `score` (100 or 0). `held_out` copies the scenario's `held_out` flag. Cells with `held_out: true` are written to scores.json for the human report only. They are never passed to the rewriter or the simulator, and their failure reasons never enter learnings.md. The iteration runner returns tuning-set `failure_reasons` only; held-out failures appear in `cell_scores` for scoring.

learnings.md holds judge-derived fix notes from tuning cells. It goes to the rewriter only, never to the simulator or a judge. A fix counts only once it is edited into SKILL.md.

## Scripted cells

An assertion with a `check` field is scored by `scripts/eval_checks.py`, not the judge panel. Its cell has `judge_scores: []`, `score` 0 or 100, and three extra fields:

| Field | Type | Notes |
|---|---|---|
| `scored_by` | string | `"check"`. Absent on judge-scored cells. |
| `check_kind` | string | `regex`, `json_schema` or `command` |
| `evidence` | string | What the script saw: the match, schema errors, or exit status with captured output. Always present. |

`reason` holds the evidence for a failing scripted cell and is null for a passing one.

## Architecture block

The `architecture` key is optional on older runs. Present on all runs after Step 6 was added.

| Field | Type | Description |
|---|---|---|
| `architecture_score` | float 0–100 | `confirmed_passed / 7 * 100` |
| `signals` | object | Per-signal A1–A7 pass (true) / fail (false) |
| `recommendations` | array | Confirmed findings with lifecycle labels |

### Recommendation record

| Field | Type | Notes |
|---|---|---|
| `signal` | string | A1–A7 |
| `finding` | string | One sentence |
| `location` | string | `path:line` |
| `recommendation` | string | One sentence |
| `proposed_agent` | string\|null | null for non-extraction findings |
| `consumers` | array\|null | Skills that would consume proposed agent |
| `benefit` | string | Value of the change |
| `effort` | string | low\|medium\|high |
| `lifecycle` | string | NEW \| PERSISTING \| RESOLVED |
```
