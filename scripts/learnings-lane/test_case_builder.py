#!/usr/bin/env python3
"""test_case_builder.py: learnings-lane step that turns a mistake group's newest member into one test case (scenario).

What: build_test_case(skill, group, rows, rewriter, ...) returns {"scenario", "group_id", "kind", "member_id", "from_transcript"}.
  scenario is the eval.json test case input (name, prompt, context, guards_against, source_id, correction_kind, held_out,
  retired false); it passes eval_checks.scenario_format_errors. The assertions are drafted elsewhere. The tested model reads
  prompt and context, so context is empty and the mistake's description goes in guards_against, which is for humans only.
  - newest member: the group member with the latest timestamp (ties: later in rows).
  - source_id: the mistake group id (or the learning id when no group is given). correction_kind: eval_eligibility.classify
    on the newest member, else the most common kind among the other members, else BuildError (never guessed).
  - The prompt is a snapshot built when the case is built: it holds the text itself, never the transcript path, so the case
    still runs after the transcript aged out or when its ref points at another machine's /Users/<name>/ path.
  - Sanitizing rule (one function, sanitize): a session about dotfiles itself (the evidence ref sits in a project folder
    named for dotfiles) keeps a trimmed real excerpt, with secrets still redacted. Any other session goes through the
    rewriter (a model asked for a generic rewrite) and then the scrubber, which removes code, URLs, emails, secrets, paths,
    ticket ids and the given client names whatever the rewriter wrote. leaks(text) must then be empty or BuildError.
    sanitize_output(text, dotfiles) applies the same rule to a calibration output.
  - Conversational skills (conversational_skills.json) get next-turn cases: the prompt is the conversation up to just before
    the mistaken message plus the instruction to write only the skill's next message. Needs the transcript (BuildError when
    it is missing or the mistake cannot be located). Single-shot skills get a normal input; with no transcript the input
    is rewritten from the learning's own text.
  - names: client names to remove. Callers pass them; env LANE_SCRUB_NAMES may point at a file with one name per line.
  rewriter(request) returns {"text": ...}; make_rewriter() backs it with claude -p (test_case_input_prompt.md). Tests inject stubs.
CLI: none.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from lane_loader import load_module  # noqa: E402
sys.path.remove(str(HERE))

config = load_module("config", HERE / "config.py")
eval_case = load_module("eval_case", HERE / "eval_case.py")
eval_eligibility = load_module("eval_eligibility", HERE / "eval_eligibility.py")
mistake_grouping = load_module("mistake_grouping", HERE / "mistake_grouping.py")

REWRITER_PROMPT = HERE / "test_case_input_prompt.md"
CONVERSATIONAL = set(json.loads((HERE / "conversational_skills.json").read_text())["skills"])
MAX_EXCERPT_CHARS = 1500
MAX_CONVERSATION_MESSAGES = 12
MAX_MESSAGE_CHARS = 1200
REWRITE_ATTEMPTS = 2
# Skills that read a pasted source document, with the schema their own input gate checks it against. A case for one of
# them must paste a document that passes that gate, or the skill stops at its first step and the case tests nothing.
SOURCE_DOC_SCHEMAS = {"to-tasks": ("seed", "seed-schema.json")}
CONTRACTS_DIR = HERE.parent.parent / "contracts"
VALIDATE_SCHEMA = HERE.parent / "shared" / "validate-schema.sh"
NEXT_TURN_INSTRUCTION = ("Write only your next message in this conversation, as the assistant. "
                         "Do not write the user's reply or any later turn.")


class BuildError(RuntimeError):
    """No usable test case can be built from this group."""


# --- the scrubber ---------------------------------------------------------------------------------------------------

FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
INLINE = re.compile(r"`[^`\n]+`")
# A link ends at whitespace, a quote or an angle bracket, so a link inside a JSON string keeps its closing quote.
URL = re.compile(r"\b(?:https?|ssh|git)://[^\s\"'<>]+|\bgit@[^\s\"'<>]+:[^\s\"'<>]+|\bwww\.[^\s\"'<>]+", re.I)
EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
SECRET = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{20,})")
ABS_PATH = re.compile(r"(?<![\w/.:~-])/(?:[\w.@+-]+/)+[\w.@+-]*|~/[\w.@+/-]*|(?<![\w])[A-Za-z]:\\[\w\\. -]+")
REL_PATH = re.compile(r"(?<![\w/])\.{0,2}/?[\w.@+-]+(?:/[\w.@+-]+){2,}/?(?![\w/])|(?<![\w/])[\w.@+-]+(?:/[\w.@+-]+)*/[\w@+-]+\.\w{1,6}\b")
FILE_NAME = re.compile(r"\b[\w@+-]+\.(?:py|pyi|ts|tsx|js|jsx|mjs|cjs|json|jsonl|md|mdx|sh|bash|zsh|yml|yaml|toml|ini|cfg|sql|html|css|scss|go|rs|rb|java|kt|swift|c|cc|cpp|h|hpp|lock|env|txt)\b")
# Task ids (T-0001, from next-task-id.sh) are structure, not tickets: a task file needs them to say what blocks what.
TICKET = re.compile(r"\b(?!T-\d{4,}\b)[A-Z][A-Z0-9]{0,9}-\d+\b")
ISSUE_REF = re.compile(r"(?<![\w&])#\d{1,7}\b")
SHA = re.compile(r"\b[0-9a-f]{7,40}\b")
# What leaks() reports: anything the scrubber would have to remove.
LEAK_PATTERNS = {"code": (FENCE, INLINE), "url": (URL,), "email": (EMAIL,), "secret": (SECRET,),
                 "path": (ABS_PATH, REL_PATH, FILE_NAME), "ticket": (TICKET, ISSUE_REF)}


def load_names(path=None):
    """Client names from the file env LANE_SCRUB_NAMES points at (one per line); [] when unset or unreadable."""
    path = path or os.environ.get("LANE_SCRUB_NAMES")
    if not path:
        return []
    try:
        return [n.strip() for n in Path(path).expanduser().read_text().splitlines() if n.strip() and not n.startswith("#")]
    except OSError:
        return []


def name_pattern(names):
    names = sorted({n for n in names if n and n.strip()}, key=len, reverse=True)
    if not names:
        return None
    return re.compile("|".join(rf"(?<!\w){re.escape(n)}(?!\w)" for n in names), re.I)


def redact_secrets(text):
    return SECRET.sub("[secret]", text)


def scrub(text, names=()):
    """text with code, links, emails, secrets, paths, ticket ids, commit ids and the given client names replaced by plain stand-ins."""
    text = FENCE.sub("[code omitted]", text)
    text = INLINE.sub("[code omitted]", text)
    text = URL.sub("[link]", text)
    text = EMAIL.sub("[email]", text)
    text = SECRET.sub("[secret]", text)
    text = ABS_PATH.sub("[path]", text)
    text = REL_PATH.sub("[path]", text)
    text = FILE_NAME.sub("[file]", text)
    text = TICKET.sub("[ticket]", text)
    text = ISSUE_REF.sub("[ticket]", text)
    text = SHA.sub(lambda m: "[commit]" if re.search(r"\d", m.group(0)) and re.search(r"[a-f]", m.group(0)) else m.group(0), text)
    pattern = name_pattern(names)
    if pattern:
        text = pattern.sub("the client", text)
    return text


def leaks(text, names=()):
    """What a sanitized text still holds: a list of kinds ("code", "path", "ticket", ..., "client"). [] means clean."""
    found = [kind for kind, patterns in LEAK_PATTERNS.items() if any(p.search(text) for p in patterns)]
    pattern = name_pattern(names)
    if pattern and pattern.search(text):
        found.append("client")
    return found


def sanitize(text, dotfiles=False, names=()):
    """The one sanitizing rule. Dotfiles session: the real text, secrets redacted. Anything else: scrubbed."""
    return redact_secrets(text) if dotfiles else scrub(text, names)


def sanitize_output(text, dotfiles=False, names=()):
    """The rule applied to a calibration output (a known-good or known-bad skill output kept under runs/<skill>/).
    A JSON object or array is sanitized value by value (keys and strings) and dumped again, so it stays valid JSON for
    the judge. Scrubbing the raw text would let a stand-in swallow quotes and escapes. Any other text is sanitized whole."""
    try:
        doc = json.loads(text)
    except (TypeError, ValueError):
        doc = None
    if not isinstance(doc, (dict, list)):
        return sanitize(text, dotfiles, names)
    return json.dumps(_sanitize_json(doc, dotfiles, names), indent=1, ensure_ascii=False)


def _sanitize_json(obj, dotfiles, names):
    if isinstance(obj, dict):
        return {sanitize(k, dotfiles, names): _sanitize_json(v, dotfiles, names) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json(v, dotfiles, names) for v in obj]
    return sanitize(obj, dotfiles, names) if isinstance(obj, str) else obj


# --- the source session ---------------------------------------------------------------------------------------------

def about_dotfiles(row):
    """True when the learning's transcript lives in a Claude Code project folder named for dotfiles itself."""
    for ev in row.get("evidence") or []:
        ref = ev.get("ref") if isinstance(ev, dict) else None
        if isinstance(ref, str) and re.search(r"/projects/[^/]*dotfiles/", ref.replace("\\", "/")):
            return True
    return False


def resolve_ref(ref, home=None):
    """Existing Path for a transcript ref, or None. A /Users/<name>/ ref from another machine is retried under this home."""
    home = Path(home) if home else Path.home()
    path = Path(ref).expanduser()
    if path.is_file():
        return path
    m = re.match(r"/Users/[^/]+/(.*)", str(ref))
    if m and (home / m.group(1)).is_file():
        return home / m.group(1)
    return None


def block_text(content):
    """The plain text of a message's content: text blocks only (tool calls and tool results are left out)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


def read_transcript(path):
    """[{"role", "text"}] for the user and assistant text turns of a Claude Code session JSONL, in order. [] when unreadable."""
    messages = []
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict) or obj.get("type") not in ("user", "assistant") or obj.get("isSidechain") or obj.get("isMeta"):
            continue
        message = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        text = block_text(message.get("content")).strip()
        if text:
            messages.append({"role": obj["type"], "text": text})
    return messages


def evidence_quotes(row):
    return [ev["quote"] for ev in row.get("evidence") or [] if isinstance(ev, dict) and isinstance(ev.get("quote"), str) and ev["quote"].strip()]


def locate_mistake(messages, quotes):
    """Index of the mistaken (assistant) message: the one holding an evidence quote, or the assistant turn before a user turn that does. None if not found."""
    for quote in quotes:
        for i, m in enumerate(messages):
            if quote in m["text"]:
                if m["role"] == "assistant":
                    return i
                before = [j for j in range(i) if messages[j]["role"] == "assistant"]
                if before:
                    return before[-1]
    return None


def conversation_prefix(messages, quotes):
    """The turns up to just before the mistaken message, ending on a user turn. [] when the mistake cannot be located."""
    cut = locate_mistake(messages, quotes)
    if cut is None:
        return []
    prefix = messages[:cut]
    while prefix and prefix[-1]["role"] != "user":
        prefix.pop()
    return prefix[-MAX_CONVERSATION_MESSAGES:]


def render_conversation(messages, limit=MAX_MESSAGE_CHARS):
    return "\n".join(f"[{m['role']}] {m['text'][:limit]}" for m in messages)


def trim(text, limit=MAX_EXCERPT_CHARS):
    return text if len(text) <= limit else text[:limit].rstrip() + " [cut]"


# --- building the case ----------------------------------------------------------------------------------------------

def is_conversational(skill):
    return skill in CONVERSATIONAL


def newest_member(group, rows):
    """The group's newest member row (latest timestamp; ties go to the later row)."""
    by_id = {r["id"]: (n, r) for n, r in enumerate(rows)}
    members = [by_id[i] for i in group["member_ids"] if i in by_id]
    if not members:
        raise BuildError(f"no row text for any member of {group.get('group_id')}")
    return max(members, key=lambda nr: (str(nr[1].get("timestamp") or ""), nr[0]))[1]


def kind_for(group, rows, newest):
    """Correction kind of the newest member; else the most common kind among the others. BuildError when none is sorted."""
    kind, _ = eval_eligibility.classify(newest)
    if kind != eval_eligibility.UNSORTED:
        return kind
    by_id = {r["id"]: r for r in rows}
    counts = {}
    for i in group["member_ids"]:
        k, _ = eval_eligibility.classify(by_id[i]) if i in by_id else (eval_eligibility.UNSORTED, False)
        if k != eval_eligibility.UNSORTED:
            counts[k] = counts.get(k, 0) + 1
    if not counts:
        raise BuildError(f"correction kind of {newest['id']} is unsorted")
    return max(counts, key=counts.get)


def make_rewriter():
    """Rewriter backed by claude -p with the test case model."""
    return mistake_grouping.role_agent(REWRITER_PROMPT, config.TEST_CASE_MODEL)


def generic_text(rewriter, request, names, check=None):
    """A scrubbed generic rewrite; BuildError when the rewriter gives nothing or the result still leaks.
    check(text) returns a problem string or None; a problem is sent back as previous_problem for the next attempt."""
    last = "no text"
    for _ in range(REWRITE_ATTEMPTS):
        out = rewriter(request)
        text = out.get("text") if isinstance(out, dict) else None
        if not isinstance(text, str) or not text.strip():
            last = "the rewriter returned no text"
            continue
        clean = scrub(text, names).strip()
        left = leaks(clean, names)
        if left:
            last = f"the rewrite still leaks {left}"
            continue
        problem = check(clean) if check else None
        if not problem:
            return clean
        last = problem
        request = dict(request, previous_problem=problem)
    raise BuildError(last)


def source_doc_spec(skill):
    """What the rewriter is told about the source document skill reads, or None when it reads none."""
    entry = SOURCE_DOC_SCHEMAS.get(skill)
    if not entry:
        return None
    kind, schema_file = entry
    schema = json.loads((CONTRACTS_DIR / schema_file).read_text())
    return {"kind": kind, "schema_version": (schema.get("properties", {}).get("schema_version") or {}).get("const"),
            "required": list(schema.get("required") or []), "example": (schema.get("examples") or [None])[0]}


def pasted_json(text):
    """The first JSON object pasted in text, or None."""
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _end = decoder.raw_decode(text, m.start())
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def source_doc_problem(skill, text, row):
    """Why the pasted source document would stop skill at its input gate, or None when it passes (or skill reads none).
    The same validate-schema.sh --instance call the skill makes; open threads make a draft seed, which the skill refuses,
    so they are allowed only when the correction itself is about threads, and then status must say draft."""
    entry = SOURCE_DOC_SCHEMAS.get(skill)
    if not entry:
        return None
    kind, schema_file = entry
    doc = pasted_json(text)
    if doc is None:
        return f"no pasted {kind} JSON: paste the whole {kind} as plain JSON after the request"
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
        json.dump(doc, handle)
    try:
        proc = subprocess.run(["bash", str(VALIDATE_SCHEMA), "--instance", str(CONTRACTS_DIR / schema_file), handle.name],
                              capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(handle.name)
    if proc.returncode:
        detail = " ".join((proc.stderr or proc.stdout).replace(os.path.basename(handle.name), kind).split())[:600]
        return f"the pasted {kind} fails the skill's input check ({schema_file}): {detail}"
    threads = doc.get("open_threads") or []
    about = " ".join(str((row or {}).get(k) or "") for k in ("problem", "lesson", "why_missed")).lower()
    if threads and "thread" not in about:
        return (f"the pasted {kind} has open_threads, so the skill refuses it as a draft: "
                "leave open_threads empty and set status to \"ready\"")
    want = "draft" if threads else "ready"
    if doc.get("status") != want:
        return f"status must be \"{want}\" when open_threads is {'non-empty' if threads else 'empty'}"
    return None


def scenario_name(source_id, kind, taken):
    base = re.sub(r"[^a-z0-9]+", "_", f"{source_id}_{kind}".lower()).strip("_")
    base = base if re.match(r"[a-z]", base) else "case_" + base
    name, n = base, 1
    while name in taken:
        n += 1
        name = f"{base}_{n}"
    return name


def read_source(row, reader, home=None):
    """(messages, ref) from the row's first readable transcript ref; ([], None) when none can be read."""
    for ev in row.get("evidence") or []:
        ref = ev.get("ref") if isinstance(ev, dict) else None
        if isinstance(ref, str) and ev.get("source", "transcript") == "transcript":
            path = resolve_ref(ref, home)
            messages = reader(path) if path else []
            if messages:
                return messages, ref
    return [], None


def build_test_case(skill, group, rows, rewriter, doc=None, names=None, reader=read_transcript, home=None, member=None):
    """One test case from the newest member of group (or from member when given, e.g. the newest verifiable one). See the module doc. doc: the eval.json so far (name uniqueness, held-out balance)."""
    doc = doc or {}
    names = load_names() if names is None else list(names)
    newest = member if member is not None else newest_member(group, rows)
    kind = kind_for(group, rows, newest)
    dotfiles = about_dotfiles(newest)
    messages, _ref = read_source(newest, reader, home)
    quotes = evidence_quotes(newest)
    conversational = is_conversational(skill)
    request = {"skill": skill, "problem": newest.get("problem"), "why_missed": newest.get("why_missed"),
               "lesson": newest.get("lesson"), "source_text": "", "conversation": ""}
    if conversational:
        prefix = conversation_prefix(messages, quotes)
        if not prefix:
            raise BuildError(f"{newest['id']}: no readable transcript with the mistake located; a next-turn case needs the conversation")
        if dotfiles:
            body = sanitize(render_conversation(prefix), True, names)
        else:
            body = generic_text(rewriter, dict(request, mode="next_turn", conversation=render_conversation(prefix)), names)
        prompt = (f"You are running the {skill} skill in this conversation so far.\n\n<conversation>\n{body}\n</conversation>\n\n"
                  f"{NEXT_TURN_INSTRUCTION}")
    else:
        cut = locate_mistake(messages, quotes)
        users = [m["text"] for m in (messages[:cut] if cut is not None else messages) if m["role"] == "user"]
        excerpt = trim(users[-1]) if users else ""
        spec = source_doc_spec(skill)
        check = (lambda text: source_doc_problem(skill, text, newest)) if spec else None
        prompt = sanitize(excerpt, True, names) if dotfiles and excerpt else None
        if prompt is None or (check and check(prompt)):  # a real excerpt that pastes no passing document is rewritten
            single = dict(request, mode="single_shot", source_text=excerpt)
            if spec:
                single["source_doc"] = spec
            prompt = generic_text(rewriter, single, names, check)
    source_id = group.get("group_id") or newest["id"]
    taken = {s.get("name") for s in doc.get("scenarios") or [] if isinstance(s, dict)}
    name = scenario_name(source_id, kind, taken)
    mistake = group.get("mistake") or newest.get("problem") or ""
    guards_against = trim(sanitize(mistake, dotfiles, names), 300)
    # context is sent to the simulator and the judges, so the mistake goes under its own key, which neither reads.
    scenario = {"name": name, "prompt": prompt, "context": "", "guards_against": guards_against, "source_id": source_id, "correction_kind": kind,
                "held_out": eval_case.held_out_side(source_id, name, doc or None, kind) if doc else eval_case.held_out_side(source_id, name),
                "retired": False}
    if not dotfiles:
        left = leaks(scenario["prompt"] + "\n" + scenario["guards_against"], names)
        if left:
            raise BuildError(f"the built case still leaks {left}")
    return {"scenario": scenario, "group_id": group.get("group_id"), "kind": kind, "member_id": newest["id"],
            "from_transcript": bool(messages)}
