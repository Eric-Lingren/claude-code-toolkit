import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "watcher-core"))
import open_request_kit as kit  # noqa: E402


def test_add_take_order_and_staleness(tmp_path):
    kit.add(str(tmp_path), "11", now=1000.0)
    kit.add(str(tmp_path), "", now=1500.0)
    kit.add(str(tmp_path), "12", now=2000.0)
    assert kit.take(str(tmp_path), now=2100.0) == ["", "12"]
    assert kit.take(str(tmp_path), now=2100.0) == []


def test_take_with_no_directory(tmp_path):
    assert kit.take(str(tmp_path / "none")) == []
