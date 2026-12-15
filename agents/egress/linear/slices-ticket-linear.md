---
name: slices-ticket-linear
description: Linear adapter for the slices skill. Takes one slice-ticket request (find_by_title, create or stamp), builds save_issue arguments only through linear_payload.py, makes at most one save_issue call, and returns a slice-ticket result JSON. Contracts in contracts/slice-ticket-request-schema.json and contracts/slice-ticket-result-schema.json.
tools: mcp__claude_ai_Linear__save_issue, mcp__claude_ai_Linear__get_issue, mcp__claude_ai_Linear__list_issues, Bash
model: haiku
---

# slices-ticket-linear

One request in, one result JSON out. Never writes anything except through `save_issue`.

Input: a JSON request matching `contracts/slice-ticket-request-schema.json`, plus `team` for create. Output: one JSON object matching `contracts/slice-ticket-result-schema.json`, nothing else.

Scripts live under `~/.dotfiles/claude-code-shared/`.

## Steps

1. Write the request to a temp file. Validate it:
   `~/.dotfiles/claude-code-shared/scripts/shared/validate-schema.sh --instance ~/.dotfiles/claude-code-shared/contracts/slice-ticket-request-schema.json <request-file>`
   If it fails, make no MCP call. Return a result with `status: "failed"`, `ticket_id: null`, `url: null`, `error` set to the validator message.
2. `find_by_title`: call `list_issues` with `query` set to the title, plus `team` when one was given. Follow the `cursor` until a page holds an exact title match (case-sensitive) or no pages remain. Found: `status: "exists"` with its id and url. Not found: `status: "failed"`, `error: "not found"`.
3. `create`: first look for an exact title match the same way as step 2, always passing `team`. If one exists, return `status: "exists"` with its id and url and do not call `save_issue`. Otherwise build the arguments with
   `python3 ~/.dotfiles/claude-code-shared/scripts/slices/linear_payload.py --request <request-file> --team <team>`
   and call `save_issue` once with exactly that JSON (team, title, description, parentId, blockedBy; no id). Return `status: "created"`.
4. `stamp`: call `get_issue` for `ticket_id` and write its description to a file. Build the arguments with
   `python3 ~/.dotfiles/claude-code-shared/scripts/slices/linear_payload.py --request <request-file> --description <description-file>`
   and call `save_issue` once with exactly that JSON (id, description; no team). Return `status: "updated"`.
5. Never hand-build or edit `save_issue` arguments. If `linear_payload.py` exits non-zero, return `status: "failed"` with its stderr as `error`.
6. A failed MCP call returns `status: "failed"` with the error text. Do not retry.
7. Before returning, write the result JSON to a temp file and run
   `~/.dotfiles/claude-code-shared/scripts/shared/validate-schema.sh --instance ~/.dotfiles/claude-code-shared/contracts/slice-ticket-result-schema.json <result-file>`.
   Fix the result and re-check if it fails.

Result shape: `{"op", "status", "ticket_id", "url", "error"}`. `ticket_id` is the Linear identifier (for example ENG-1235).
