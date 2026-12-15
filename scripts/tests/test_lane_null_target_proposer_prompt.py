"""The JSON shape the null-target proposer prompt asks for must be the shape retry_one reads."""
import importlib.util
import json
from pathlib import Path

import pytest

d = Path(__file__).resolve().parent.parent / "learnings-lane"
PROMPT = d / "null_target_proposer_prompt.md"


def load(name):
    spec = importlib.util.spec_from_file_location(name + "_pp", d / f"{name}.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


nt = load("null_target_retry")


def prompt_shape():
    """The JSON object on the line after the prompt's 'Return only this JSON' line."""
    lines = PROMPT.read_text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("Return only this JSON"))
    return json.loads(lines[start + 1])


def fill(shape, slug, ref):
    """A proposal that uses only the keys the prompt names, with a real value under each one."""
    proposal = dict(shape)
    anchor = dict(shape["absence_anchor"])
    if "improves" in proposal:
        proposal["improves"] = slug
    if "ref" in anchor:
        anchor["ref"] = ref
    if "terms" in anchor:
        anchor["terms"] = ["rollback"]
    proposal["absence_anchor"] = anchor
    return proposal


@pytest.fixture
def skills(tmp_path):
    root = tmp_path / "skills"
    (root / "alpha").mkdir(parents=True)
    (root / "alpha" / "SKILL.md").write_text("Alpha skill. Runs the build.")
    return root


def test_prompt_names_exactly_the_keys_retry_one_reads():
    shape = prompt_shape()
    assert set(shape) == {"improves", "absence_anchor"}
    assert set(shape["absence_anchor"]) == {"ref", "quote", "terms"}


def test_prompt_shaped_proposal_retargets(skills):
    ref = str(skills / "alpha" / "SKILL.md")
    proposal = fill(prompt_shape(), "alpha", ref)
    row = {"id": "a", "problem": "p", "why_missed": "w", "lesson": "l", "fix": "f", "skills_run": ["alpha"]}
    slug, reason = nt.retry_one(row, lambda req: proposal, lambda req: {"verdict": "pass", "reason": "ok"}, skills)
    assert (slug, reason) == ("alpha", None)
