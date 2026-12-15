import importlib.util
import subprocess
import sys
from pathlib import Path

LANE = Path(__file__).resolve().parents[1] / "learnings-lane"


def _loader():
    spec = importlib.util.spec_from_file_location("lane_loader_under_test", LANE / "lane_loader.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_loads_module_under_given_name_and_runs_it(tmp_path):
    f = tmp_path / "thing.py"
    f.write_text("VALUE = 41 + 1\n")
    mod = _loader().load_module("my_unique_name", f)
    assert mod.VALUE == 42
    assert mod.__name__ == "my_unique_name"


def test_not_registered_in_sys_modules(tmp_path):
    f = tmp_path / "thing.py"
    f.write_text("X = 1\n")
    _loader().load_module("lane_loader_not_cached", f)
    assert "lane_loader_not_cached" not in sys.modules


def test_each_call_returns_a_fresh_object(tmp_path):
    f = tmp_path / "thing.py"
    f.write_text("X = 1\n")
    lm = _loader().load_module
    a, b = lm("same_name", f), lm("same_name", f)
    assert a is not b
    a.X = 99
    assert b.X == 1


def test_accepts_str_and_path(tmp_path):
    f = tmp_path / "thing.py"
    f.write_text("X = 7\n")
    lm = _loader().load_module
    assert lm("n1", f).X == lm("n2", str(f)).X == 7


def test_import_error_in_target_propagates(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text("raise RuntimeError('boom')\n")
    try:
        _loader().load_module("bad", f)
    except RuntimeError as e:
        assert str(e) == "boom"
    else:
        raise AssertionError("expected RuntimeError")


def test_bootstrap_does_not_leak_lane_dir_onto_sys_path():
    """Importing a converted lane module by path must leave sys.path as it found it."""
    code = (
        "import importlib.util, sys\n"
        f"before = list(sys.path)\n"
        f"s = importlib.util.spec_from_file_location('lt', {str(LANE / 'tick_record.py')!r})\n"
        "m = importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
        "assert sys.path == before, (before, sys.path)\n"
        "assert m.append_digest\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd="/", capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_every_lane_module_loads_siblings_through_the_helper():
    """No lane module may carry its own spec_from_file_location copy (only lane_loader)."""
    offenders = [p.name for p in LANE.glob("*.py")
                 if p.name != "lane_loader.py" and "spec_from_file_location" in p.read_text()]
    assert offenders == []
