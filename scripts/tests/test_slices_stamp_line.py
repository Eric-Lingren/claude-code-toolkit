"""Tests for slices/stamp_line.py: render and apply the ticket stamp lines."""

import importlib.util
import pathlib
import subprocess
import sys

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "slices" / "stamp_line.py"

_spec = importlib.util.spec_from_file_location("stamp_line", SCRIPT)
stamp_line = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(stamp_line)

SIZE_YELLOW = "Size budget: yellow, about 300 code lines or fewer, expected flags: migration, new-dependency"
SIZE_GREEN = "Size budget: green, about 100 code lines or fewer, expected flags: none"


def _run(*args, **kwargs):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=True, **kwargs
    )


def test_render_green_no_flags():
    assert stamp_line.render_size_budget("green", 100, []) == SIZE_GREEN


def test_render_yellow_two_flags():
    assert stamp_line.render_size_budget("yellow", 300, ["migration", "new-dependency"]) == SIZE_YELLOW


def test_render_sliced():
    assert stamp_line.render_sliced(["KEY-a", "KEY-b"]) == "Sliced: 2 slices → KEY-a, KEY-b"


def test_render_has_no_label_or_tag():
    for line in (SIZE_GREEN, stamp_line.render_sliced(["K-1", "K-2"])):
        assert "(to-slices)" not in line
        assert "[" not in line


def test_apply_appends_when_missing():
    out = stamp_line.apply_line("Fix the thing.\n", SIZE_GREEN)
    assert out == f"Fix the thing.\n\n{SIZE_GREEN}\n"


def test_apply_twice_gives_one_line():
    once = stamp_line.apply_line("Fix the thing.\n", SIZE_GREEN)
    twice = stamp_line.apply_line(once, SIZE_GREEN)
    assert twice == once
    assert twice.count("Size budget:") == 1


def test_apply_replaces_changed_line():
    once = stamp_line.apply_line("Body\n", SIZE_GREEN)
    out = stamp_line.apply_line(once, SIZE_YELLOW)
    assert out.count("Size budget:") == 1
    assert SIZE_YELLOW in out and SIZE_GREEN not in out


def test_apply_collapses_existing_duplicates():
    desc = f"Body\n{SIZE_GREEN}\nmid\n{SIZE_GREEN}\n"
    out = stamp_line.apply_line(desc, SIZE_YELLOW)
    assert out == f"Body\n{SIZE_YELLOW}\nmid\n"


def test_apply_sliced_leaves_size_budget_untouched():
    sliced_old = "Sliced: 1 slice → KEY-a"
    sliced_new = stamp_line.render_sliced(["KEY-a", "KEY-b"])
    desc = f"Body\n\n{SIZE_YELLOW}\n{sliced_old}\n"
    out = stamp_line.apply_line(desc, sliced_new)
    assert out == f"Body\n\n{SIZE_YELLOW}\n{sliced_new}\n"
    assert out.count("Size budget:") == 1 and out.count("Sliced:") == 1


def test_cli_render_and_apply(tmp_path):
    line = _run("render", "size", "--band", "green", "--lines", "100").stdout.strip()
    assert line == SIZE_GREEN
    sliced = _run("render", "sliced", "--keys", "KEY-a", "KEY-b").stdout.strip()
    assert sliced == "Sliced: 2 slices → KEY-a, KEY-b"
    f = tmp_path / "d.md"
    f.write_text("Body\n")
    out = _run("apply", "--line", line, "--file", str(f)).stdout
    assert out == f"Body\n\n{line}\n"
    out2 = _run("apply", "--line", line, input=out).stdout
    assert out2 == out


def test_line_without_colon_leaves_similar_rows_alone():
    out = stamp_line.apply_line("Slicedness notes\nSliced\n", "Sliced")
    assert out == "Slicedness notes\nSliced\n"
