import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "slices" / "prediction_log.py"


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                          capture_output=True, text=True)


def slice_(sid, url):
    return {"id": sid, "est_code_lines": 20, "band": "green",
            "score": {"complexity": 3, "explanation": "x", "review_flags": []},
            "flags": [{"name": "migration", "source": "path", "waived": False}],
            "ticket_url": url}


def fixture(tmp_path, extra=()):
    data = {"source_seed": "docs/seeds/demo.json", "verdict": "split",
            "parent_ticket": {"id": "ENG-1", "url": "u", "drafted": False},
            "slices": [slice_(f"S{i}", f"https://linear.app/x/issue/ENG-{i + 1}/s")
                       for i in (1, 2, 3)] + list(extra)}
    p = tmp_path / "slices.json"
    p.write_text(json.dumps(data))
    return p


def lines(log):
    return [json.loads(x) for x in log.read_text().splitlines()]


def test_append_three_then_three_more(tmp_path):
    f, log = fixture(tmp_path), tmp_path / "log.jsonl"
    assert run("append", "--slices-file", f, "--log", log).returncode == 0
    first = log.read_text().splitlines()
    assert len(first) == 3
    rec = json.loads(first[0])
    assert rec["ticket"] == "ENG-2" and rec["predicted_score"] == 3
    assert rec["band"] == "green" and rec["flags"] == ["migration"]
    assert rec["est_code_lines"] == 20 and rec["seed"] == "docs/seeds/demo.json"
    assert rec["parent_ticket"] == "ENG-1"
    assert rec["sibling_tickets"] == ["ENG-3", "ENG-4"] and rec["timestamp"]
    assert run("append", "--slices-file", f, "--log", log).returncode == 0
    all_lines = log.read_text().splitlines()
    assert len(all_lines) == 6 and all_lines[:3] == first
    assert len(lines(log)) == 6


def test_skips_slices_without_ticket(tmp_path):
    f = fixture(tmp_path, [slice_("S4", None)])
    log = tmp_path / "log.jsonl"
    assert run("append", "--slices-file", f, "--log", log).returncode == 0
    assert len(lines(log)) == 3
    assert all(r["slice"] != "S4" for r in lines(log))


def test_missing_slices_file_exits_1_with_prefix(tmp_path):
    r = run("append", "--slices-file", tmp_path / "nope.json", "--log", tmp_path / "log.jsonl")
    assert r.returncode == 1
    assert r.stderr.startswith("prediction_log:")


@pytest.mark.parametrize("url,ticket", [
    ("https://github.com/o/r/pull/9", "#9"),
    ("https://github.com/o/r/issues/7?x=1#issuecomment-3", "#7"),
    ("https://tickets.example/T-5/", "T-5"),
])
def test_ticket_id_from_url_shapes(tmp_path, url, ticket):
    f = fixture(tmp_path, [slice_("S4", url)])
    log = tmp_path / "log.jsonl"
    assert run("append", "--slices-file", f, "--log", log).returncode == 0
    assert lines(log)[-1]["ticket"] == ticket
