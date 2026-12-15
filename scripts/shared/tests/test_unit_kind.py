"""Tests for unit_kind.py: the shared skill/agent/contract unit matching rule."""
import importlib.util
import pathlib

import pytest

PATH = pathlib.Path(__file__).resolve().parents[1] / "unit_kind.py"


def _load():
    spec = importlib.util.spec_from_file_location("unit_kind", PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("improves_type,kind", [
    ("skill", "skill"), ("agent", "agent"), ("contract", "contract"),
    ("process", None), ("", None), (None, None), ("bogus", None),
])
def test_unit_kind(improves_type, kind):
    assert _load().unit_kind(improves_type) == kind


def test_touches_unit_requires_kind_and_name():
    module = _load()
    units = ["agent:debug", "script:debug", "skill:other"]
    assert not module.touches_unit(units, "debug", "skill")
    assert module.touches_unit(units, "debug", "agent")
    assert not module.touches_unit(units, "debug", "contract")
    assert module.touches_unit(units, "other", "skill")


def test_touches_unit_name_may_contain_colon_or_slash():
    module = _load()
    assert module.touches_unit(["skill:a:b"], "a:b", "skill")


def test_touches_unit_unmapped_type_never_matches():
    assert not _load().touches_unit(["skill:debug"], "debug", "process")
    assert not _load().touches_unit(["skill:debug"], "debug", None)


def test_touches_unit_tolerates_bad_input():
    module = _load()
    assert not module.touches_unit(None, "debug", "skill")
    assert not module.touches_unit([None, 3, "nocolon"], "debug", "skill")
