import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "slices" / "linear_payload.py"
AGENT = ROOT / "agents" / "egress" / "linear" / "slices-ticket-linear.md"
RES_SCHEMA = ROOT / "contracts" / "slice-ticket-result-schema.json"
VALIDATE = ROOT / "scripts" / "shared" / "validate-schema.sh"

CREATE = {"op": "create", "title": "Add export service", "body": "## Why\nSlow.\n",
          "parent": "ENG-1", "blocked_by": ["ENG-2"]}
STAMP = {"op": "stamp", "ticket_id": "ENG-5",
         "line": "Size budget: green, about 100 code lines or fewer, expected flags: none"}


def run(tmp_path, req, *extra):
    f = tmp_path / "req.json"
    f.write_text(json.dumps(req))
    return subprocess.run([sys.executable, str(SCRIPT), "--request", str(f), *extra],
                          capture_output=True, text=True)


def test_create_payload(tmp_path):
    r = run(tmp_path, CREATE, "--team", "ENG")
    assert r.returncode == 0, r.stderr
    p = json.loads(r.stdout)
    assert p == {"team": "ENG", "title": "Add export service", "description": "## Why\nSlow.\n",
                 "parentId": "ENG-1", "blockedBy": ["ENG-2"]}
    assert "id" not in p


def test_stamp_payload(tmp_path):
    d = tmp_path / "desc.md"
    d.write_text("## Why\nSlow.\n\nSize budget: red, about 900 code lines or fewer, expected flags: x\n")
    r = run(tmp_path, STAMP, "--description", str(d))
    assert r.returncode == 0, r.stderr
    p = json.loads(r.stdout)
    assert p["id"] == "ENG-5"
    assert "team" not in p
    assert len(re.findall(r"^Size budget:", p["description"], re.M)) == 1
    assert "green" in p["description"] and "red" not in p["description"]


def test_invalid_request_no_payload(tmp_path):
    r = run(tmp_path, {"op": "create", "title": "x"}, "--team", "ENG")
    assert r.returncode != 0
    assert r.stdout.strip() == ""


def test_agent_frontmatter_and_schemas():
    text = AGENT.read_text()
    fm = text.split("---")[1]
    tools = re.search(r"^tools:\s*(.+)$", fm, re.M).group(1)
    assert sorted(t.strip() for t in tools.split(",")) == sorted([
        "mcp__claude_ai_Linear__save_issue", "mcp__claude_ai_Linear__get_issue",
        "mcp__claude_ai_Linear__list_issues", "Bash"])
    assert "slice-ticket-request-schema.json" in text
    assert "slice-ticket-result-schema.json" in text


def test_result_examples_validate():
    r = subprocess.run(["bash", str(VALIDATE), str(RES_SCHEMA)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("req,extra", [
    (CREATE, []),
    (STAMP, []),
    ({"op": "find_by_title", "title": "Add export service"}, ["--team", "ENG"]),
], ids=["create-no-team", "stamp-no-description", "find-by-title"])
def test_requests_without_a_payload_fail(tmp_path, req, extra):
    r = run(tmp_path, req, *extra)
    assert r.returncode != 0
    assert r.stdout.strip() == ""
