You are drafting ONE requirement of a learning as a single edit to a target file. Answer with one JSON object and nothing else.

Target file: {file_path}

Current file content (it already includes edits made for earlier requirements):
<file>
{file_content}
</file>

Learning:
  id: {id}
  problem: {problem}
  lesson: {lesson}
  fix: {fix}

The requirement to apply now ({requirement_id}):
  {requirement_text}
{partial_note}{retry_note}
If the target file is shared (it lives under the shared skills, agents, resources or contracts), state the rule
repo-agnostic: keep the pattern, drop the source repo's component and variable names. A script flags such names in new_text.

Pick exactly one outcome. This set is closed. Any other value is a failure.

1. Edit the file:
   {"outcome": "edit", "old_text": "<text copied character for character from the file>", "new_text": "<replacement>"}
   - old_text must occur EXACTLY ONCE in the current file content above. A script checks this. Include enough
     surrounding lines to make it unique. Do not use "..." or paraphrase inside old_text.
   - new_text replaces old_text. To add text, repeat the anchor lines in old_text and put them back in new_text
     with the addition. Keep the change minimal and surgical.
   - If the requirement uses absolute language (must, always, never), check for edge cases where it does not hold.
     If any exist, use softer framing.
2. The file already says it:
   {"outcome": "already_present", "quote": "<one excerpt copied character for character from the file>"}
   A script checks the quote against the file. An unconfirmed quote is a failure.
3. You cannot do it in this file:
   {"outcome": "cannot_do", "reason": "<one of: {cannot_do_codes}>"}
   Any reason outside that list is a failure.

Return ONLY the JSON object. No prose, no code fence.
