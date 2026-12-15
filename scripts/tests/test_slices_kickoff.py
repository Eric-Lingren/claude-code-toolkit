"""Tests for slices/kickoff.py: one kickoff prompt per ticketed slice."""

import json
import pathlib
import subprocess
import sys

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "slices" / "kickoff.py"


def _doc(urls):
    return {"slices": [{"id": f"S{i + 1}", "title": f"Slice {i + 1}", "ticket_url": u}
                       for i, u in enumerate(urls)]}


def _run(tmp_path, doc):
    f = tmp_path / "slices.json"
    f.write_text(json.dumps(doc))
    r = subprocess.run([sys.executable, str(SCRIPT), "--slices-file", str(f)],
                       capture_output=True, text=True, check=True)
    return r.stdout


def test_three_ticketed_slices_print_three_prompts(tmp_path):
    base = "https://github.com/o/r/issues/"
    out = _run(tmp_path, _doc([base + "11", base + "12", base + "13"]))
    prompts = [p for p in out.split("\n---\n") if p.strip()]
    assert len(prompts) == 3
    for p, me, sibs in zip(prompts, ["#11", "#12", "#13"],
                           [("#12", "#13"), ("#11", "#13"), ("#11", "#12")]):
        assert p.strip().startswith(f"/grill-me {me}")
        oos = [ln for ln in p.splitlines() if "Out of scope" in ln][0]
        for s in sibs:
            assert s in oos
        assert me not in oos
        assert "acceptance criteria are the scope" in p
        assert "already grilled and split" in p
        assert "size budget" in p
        assert "generating a seed" in p


def test_linear_keys(tmp_path):
    out = _run(tmp_path, _doc(["https://linear.app/t/issue/ENG-7/a", "https://linear.app/t/issue/ENG-8/b"]))
    assert "/grill-me ENG-7" in out and "/grill-me ENG-8" in out


def test_slices_without_ticket_url_print_nothing(tmp_path):
    assert _run(tmp_path, _doc([None, None])) == ""
    out = _run(tmp_path, _doc(["https://github.com/o/r/issues/5", None]))
    assert out.count("/grill-me") == 1
