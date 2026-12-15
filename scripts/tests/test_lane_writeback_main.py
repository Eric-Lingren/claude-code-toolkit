"""CLI push gate of lane_writeback.main(): learnings_push runs only when write-back applied or returned something, and never with --no-push. Write-back and the push are stubbed; no git or gh call is made."""
import importlib.util
from pathlib import Path

import pytest

lane_dir = Path(__file__).resolve().parent.parent / "learnings-lane"
spec = importlib.util.spec_from_file_location("lane_writeback_main_gate", lane_dir / "lane_writeback.py")
wb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wb)


def _run(monkeypatch, result, argv=("--repo", "/nowhere")):
    pushes = []

    class FakePush:
        @staticmethod
        def push_learnings(repo):
            pushes.append(repo)
            return {"message": "pushed"}

    monkeypatch.setattr(wb, "writeback", lambda repo=None, **kw: result)
    monkeypatch.setattr(wb, "load_module", lambda name, path: FakePush)
    rc = wb.main(list(argv))
    return rc, pushes


def _res(**extra):
    return {"applied": [], "rejected": [], "errors": [], **extra}


@pytest.mark.parametrize("extra", [{"applied": ["L1"]}, {"returned": ["L1"]}, {"reverted": ["L1"]}])
def test_pushes_when_something_changed(monkeypatch, extra):
    rc, pushes = _run(monkeypatch, _res(**extra))
    assert rc == 0 and pushes == ["/nowhere"]


def test_no_push_when_nothing_changed(monkeypatch):
    rc, pushes = _run(monkeypatch, _res())
    assert rc == 0 and pushes == []


def test_rejected_alone_does_not_push(monkeypatch):
    rc, pushes = _run(monkeypatch, _res(rejected=["L1"]))
    assert pushes == []


def test_no_push_flag_suppresses_push(monkeypatch):
    rc, pushes = _run(monkeypatch, _res(applied=["L1"]), argv=("--repo", "/nowhere", "--no-push"))
    assert rc == 0 and pushes == []


def test_errors_return_1_and_still_push_when_applied(monkeypatch):
    rc, pushes = _run(monkeypatch, _res(applied=["L1"], errors=["boom"]))
    assert rc == 1 and pushes == ["/nowhere"]
