"""Tests for slices/gate.py: decide() parity table and band boundaries."""

import json
import pathlib
import subprocess
import sys

import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "slices"
sys.path.insert(0, str(SCRIPTS))

import gate  # noqa: E402

TH = json.loads((SCRIPTS.parents[1] / "resources" / "slices" / "default-thresholds.json").read_text())

RT = [{"path": "src/app.py"}]
DOCS = [{"path": "docs/guide.md"}]


def run(score, lines=10, files=RT, flags=(), floor=False, path_flags=(), waive=()):
    spec = {"files": files, "est_code_lines": lines, "floor": floor}
    return gate.gate(TH, spec, {"score": score, "flags": list(flags)},
                     [{"name": n, "source": "path"} for n in path_flags], waive)


# Expected labels derived by reading score_pr.py decide() with s == g == score.
PARITY = [
    ("skip", 1, 10, RT, [], "review: skip", "complexity: XS (1pt)"),
    ("skip-2", 2, 10, RT, [], "review: skip", "complexity: S (2pt)"),
    ("skim", 3, 10, RT, [], "review: skim", "complexity: S (2pt)"),
    ("check flags", 2, 10, RT, ["auth"], "review: check flags", "complexity: S (2pt)"),
    ("thorough by score", 4, 10, RT, [], "review: thorough", "complexity: M (3pt)"),
    ("thorough by lines", 3, 300, RT, [], "review: thorough", "complexity: S (2pt)"),
    ("below lines limit", 3, 299, RT, [], "review: skim", "complexity: S (2pt)"),
    ("non-runtime cap on score", 5, 10, DOCS, [], "review: skim", "complexity: M (3pt)"),
    ("non-runtime cap on lines", 1, 900, DOCS, [], "review: skip", "complexity: XS (1pt)"),
    ("non-runtime blocking flag", 5, 10, DOCS, ["auth"], "review: thorough", "complexity: M (3pt)"),
    ("non-runtime blocking flag low", 2, 10, DOCS, ["auth"], "review: check flags", "complexity: S (2pt)"),
    ("spec-only", 1, 10, RT, ["spec-only"], "review: skim", "complexity: XS (1pt)"),
    ("spec-only with blocking", 1, 10, RT, ["spec-only", "auth"], "review: check flags", "complexity: XS (1pt)"),
    ("github dir is runtime", 4, 10, [{"path": ".github/x.md"}], [], "review: thorough", "complexity: M (3pt)"),
    ("size max of cuts", 7, 10, RT, [], "review: thorough", "complexity: L (5pt)"),
]


@pytest.mark.parametrize("name,score,lines,files,flags,review,size", PARITY, ids=[p[0] for p in PARITY])
def test_parity(name, score, lines, files, flags, review, size):
    out = run(score, lines, files, flags)
    assert out["review_label"] == review
    assert out["size_label"] == size


@pytest.mark.parametrize("lines,band", [(150, "green"), (151, "yellow"), (299, "yellow"), (300, "red")])
def test_line_boundaries(lines, band):
    assert run(2, lines)["band"] == band


@pytest.mark.parametrize("score,band", [(2, "green"), (3, "yellow"), (4, "red")])
def test_score_boundaries(score, band):
    assert run(score, 10)["band"] == band


def test_flagged_floor_is_blue():
    assert run(2, 10, flags=["auth"], floor=True)["band"] == "blue"


def test_flagged_non_floor_is_red():
    assert run(2, 10, flags=["auth"], floor=False)["band"] == "red"


def test_floor_red_by_score_or_lines_stays_red():
    assert run(4, 10, flags=["auth"], floor=True)["band"] == "red"
    assert run(2, 300, flags=["auth"], floor=True)["band"] == "red"


def test_waived_flag_kept_but_ignored():
    out = run(2, 10, flags=["auth"], waive=["auth"])
    assert out["band"] == "green"
    assert out["review_label"] == "review: skip"
    assert out["flags"] == [{"name": "auth", "source": "scorer", "waived": True}]


def test_flags_union_with_sources():
    out = run(2, 10, flags=["auth"], path_flags=["infra"])
    assert [(f["name"], f["source"]) for f in out["flags"]] == [("infra", "path"), ("auth", "scorer")]
    assert out["band"] == "red"


@pytest.mark.parametrize("floor", [True, False])
def test_non_blocking_flag_does_not_colour_the_band(floor):
    out = run(1, 10, flags=["spec-only"], floor=floor)
    assert out["band"] == "green"
    assert out["review_label"] == "review: skim"


def test_cli(tmp_path):
    files = {"t.json": {"thresholds": TH}, "s.json": {"files": RT, "est_code_lines": 5},
             "c.json": {"score": 1, "flags": []}}
    for n, v in files.items():
        (tmp_path / n).write_text(json.dumps(v))
    r = subprocess.run([sys.executable, str(SCRIPTS / "gate.py"), "--thresholds", str(tmp_path / "t.json"),
                        "--spec", str(tmp_path / "s.json"), "--scorer", str(tmp_path / "c.json")],
                       capture_output=True, text=True, check=True)
    out = json.loads(r.stdout)
    assert out["band"] == "green" and out["review_label"] == "review: skip"


@pytest.mark.parametrize("score", [0, -5, 11, "3", True])
def test_score_outside_1_to_10_is_refused(score):
    with pytest.raises(ValueError):
        run(score)
