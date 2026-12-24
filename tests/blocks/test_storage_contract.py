"""storage: refusals are errors, stored_at is real, ids are the minted ones."""

import asyncio
import base64
import sys
import time
from pathlib import Path

import pytest

from app.blocks.storage import StorageBlock

ROOT = Path(__file__).resolve().parents[2]


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def block(tmp_path):
    return StorageBlock(None, {"data_dir": str(tmp_path / "store")})


def _exec(block, input_data=None, **params):
    return _run(block.execute(input_data, params))


def test_store_then_retrieve_round_trip_with_real_timestamp(block):
    before = time.time()
    env = _exec(block, {"content": "hello", "filename": "a.txt"}, action="store")
    assert env["status"] == "success", env
    stored = env["result"]
    assert stored["file_id"].startswith("file_")
    assert before <= stored["stored_at"] <= time.time()

    env = _exec(block, {"file_id": stored["file_id"]}, action="retrieve")
    assert env["status"] == "success", env
    got = env["result"]
    assert got["content"] == "hello"
    assert got["encoding"] == "utf-8"
    assert got["filename"] == "a.txt"
    assert got["stored_at"] == stored["stored_at"] and got["stored_at"] > 0


def test_binary_content_round_trips_as_base64(block):
    raw = bytes(range(256))
    payload = base64.b64encode(raw).decode()
    env = _exec(block, {"content": payload, "encoding": "base64"}, action="store")
    fid = env["result"]["file_id"]
    got = _exec(block, {"file_id": fid}, action="retrieve")["result"]
    assert got["encoding"] == "base64"
    assert base64.b64decode(got["content"]) == raw


def test_retrieve_of_missing_file_is_an_error(block):
    env = _exec(block, {"file_id": "file_0123456789abcdef"}, action="retrieve")
    assert env["status"] == "error"
    assert env["result"]["error"] == "file_not_found"


@pytest.mark.parametrize("bad_id", ["../../etc/passwd", "file_x", "/tmp/a", 5])
def test_file_ids_other_than_minted_ones_are_refused(block, bad_id):
    for action in ("retrieve", "delete", "exists"):
        env = _exec(block, {"file_id": bad_id}, action=action)
        assert env["status"] == "error", (action, env)


@pytest.mark.parametrize(
    "payload", [{}, {"filename": "x"}, {"content": {"a": 1}}, {"content": "%%", "encoding": "base64"}]
)
def test_store_without_usable_content_is_refused(block, payload):
    env = _exec(block, payload, action="store")
    assert env["status"] == "error"
    assert "content" in env["result"]["error"]


@pytest.mark.parametrize("payload", [42, 3.5, [1, 2], True])
def test_non_object_input_is_refused_not_crashed(block, payload):
    env = _exec(block, payload, action="store")
    assert env["status"] == "error"
    assert "input must be an object" in env["result"]["error"]


@pytest.mark.parametrize("action", ["store", "retrieve", "delete", "exists", "list"])
@pytest.mark.parametrize("payload", ["plain text", "file_0123456789abcdef", '"quoted"', "[1, 2]", ""])
def test_bare_string_input_is_refused_not_stored(block, tmp_path, action, payload):
    """The declared input is a JSON object; a bare string is the wrong type."""
    env = _exec(block, payload, action=action)
    assert env["status"] == "error", env
    assert "input must be an object" in env["result"]["error"]
    store = tmp_path / "store"
    assert not store.exists() or not any(store.iterdir())


def test_json_text_of_an_object_is_that_object(block):
    env = _exec(block, '{"content": "via json text", "filename": "j.txt"}', action="store")
    assert env["status"] == "success", env
    fid = env["result"]["file_id"]
    assert _exec(block, {"file_id": fid}, action="retrieve")["result"]["content"] == "via json text"


def test_wrong_type_input_through_the_store_adapter_is_an_error(monkeypatch):
    """The Store adapter raises on an error envelope: a bare string fails the run."""
    import importlib.util

    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    spec = importlib.util.spec_from_file_location(
        "storage_adapter", ROOT / "block_registry" / "storage" / "block.py")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    monkeypatch.setattr(StorageBlock, "default_config",
                        {**StorageBlock.default_config, "backend": "memory"})
    with pytest.raises(RuntimeError, match="input must be an object"):
        adapter.run(input="just a string", action="store")


def test_no_hollow_legacy_initialize():
    """A start-up hook that only returns True is a stub: storage has none."""
    assert "_legacy_initialize" not in StorageBlock.__dict__


def test_unknown_action_is_an_error(block):
    env = _exec(block, {}, action="explode")
    assert env["status"] == "error"
    assert "Unknown action" in env["result"]["error"]


def test_list_and_delete(block):
    fid = _exec(block, {"content": "x"}, action="store")["result"]["file_id"]
    assert fid in _exec(block, {}, action="list")["result"]["files"]
    assert _exec(block, {"file_id": fid}, action="delete")["result"]["deleted"] is True
    assert _exec(block, {"file_id": fid}, action="exists")["result"]["exists"] is False


def test_memory_backend_works_standalone(monkeypatch, tmp_path):
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    block = StorageBlock()
    env = _run(block.execute({"content": "in memory"}, {"action": "store", "backend": "memory"}))
    assert env["status"] == "success", env
    assert env["result"]["backend"] == "memory"
    fid = env["result"]["file_id"]
    got = _run(block.execute({"file_id": fid}, {"action": "retrieve", "backend": "memory"}))
    assert got["status"] == "success", got
    assert got["result"]["content"] == "in memory"
    listed = _run(block.execute({}, {"action": "list", "backend": "memory"}))
    assert fid in listed["result"]["files"]


def test_unsupported_backend_is_an_error(block):
    env = _exec(block, {"content": "x"}, action="store", backend="s3")
    assert env["status"] == "error"


def test_data_dir_is_not_caller_settable(block, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    env = _exec(block, {"content": "x"}, action="store", data_dir=str(elsewhere))
    assert env["status"] == "error" and "data_dir" in env["result"]["error"]  # said, not left out in silence
    assert not elsewhere.exists()


def test_no_dir_probe_fallbacks_for_imported_names():
    """`x if 'time' in dir() else 0` always took the fallback inside a method."""
    offenders = []
    for path in (ROOT / "app").rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "in dir()" in text:
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, offenders
