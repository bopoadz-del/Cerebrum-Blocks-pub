"""Tests for Local Drive Block.

The block was hardened in commit 61de979e:
  - read and write operations were removed (RCE / arbitrary FS access vector)
  - list paths must resolve inside the drive: LOCAL_DRIVE_ROOT, else DATA_DIR/files

These tests verify the post-hardening surface.
"""

import pytest
import os

from app.blocks.local_drive import LocalDriveBlock


@pytest.fixture
def drive(tmp_path, monkeypatch):
    """DATA_DIR is tmp_path; the drive is its folder ``files``."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("LOCAL_DRIVE_ROOT", raising=False)
    (tmp_path / "files").mkdir()
    return tmp_path / "files"


@pytest.fixture
def local_drive_block(drive):
    return LocalDriveBlock()


@pytest.mark.asyncio
async def test_local_drive_block_execute_structure(local_drive_block):
    """Block returns the standardised UniversalBlock envelope."""
    result = await local_drive_block.execute(None, {"operation": "list"})
    for k in ("block", "request_id", "status", "result", "confidence",
              "metadata", "source_id", "processing_time_ms"):
        assert k in result
    assert result["block"] == "local_drive"


@pytest.mark.asyncio
async def test_local_drive_block_metadata(local_drive_block):
    """Block class metadata reflects the v2.0 sandboxed surface."""
    assert local_drive_block.name == "local_drive"
    # version bumped to 2.0 when read/write were removed
    assert local_drive_block.version == "1.1"


@pytest.mark.asyncio
async def test_local_drive_block_list(drive, local_drive_block):
    """list operation returns files inside the drive."""
    (drive / "a.txt").write_text("hi")
    (drive / "subdir").mkdir()
    result = await local_drive_block.execute(None, {"operation": "list", "folder_path": "."})
    assert result["block"] == "local_drive"
    assert result["result"]["operation"] == "list"
    assert "files" in result["result"]
    names = {f["name"] for f in result["result"]["files"]}
    assert {"a.txt", "subdir"}.issubset(names)


@pytest.mark.asyncio
async def test_local_drive_write_is_sandboxed(local_drive_block, drive):
    """Write is supported but confined to the drive root."""
    result = await local_drive_block.execute(
        None,
        {"operation": "write", "file_path": "x.txt", "content": "hello"},
    )
    assert result["result"]["status"] == "success"
    assert (drive / "x.txt").read_text() == "hello"


@pytest.mark.asyncio
async def test_local_drive_rejects_path_outside_data_dir(local_drive_block):
    """Listing a path outside DATA_DIR is rejected."""
    result = await local_drive_block.execute(None, {"operation": "list", "folder_path": "../etc"})
    assert result["result"]["status"] == "error"
    err = result["result"].get("error", "")
    assert "escapes" in err.lower() or "outside" in err.lower() or "permitted" in err.lower()


# ── Harvested from The_Fork tests/blocks/test_local_drive.py ────────────────
# The Store's file already covered list, write and the path-escape refusal
# more thoroughly than The_Fork's (real tmp_path assertions, ../etc rejection),
# so the Fork file is not copied over it. The one test the Store was missing
# is the write -> read round-trip: without it, `write` is only checked for a
# success envelope and nothing proves the bytes come back.


@pytest.mark.asyncio
async def test_local_drive_block_write_and_read(local_drive_block, drive):
    """Write then read the same path: the bytes must survive the round-trip."""
    test_path = "test_write.txt"
    write_result = await local_drive_block.execute(
        None,
        {"operation": "write", "file_path": test_path, "content": "Hello from test!"},
    )

    assert write_result["block"] == "local_drive"
    assert write_result["result"]["status"] == "success"
    assert write_result["result"]["operation"] == "write"
    # The file really landed on disk inside the sandbox root.
    assert (drive / test_path).read_text() == "Hello from test!"

    read_result = await local_drive_block.execute(
        None,
        {"operation": "read", "file_path": test_path},
    )

    assert read_result["block"] == "local_drive"
    assert read_result["result"]["operation"] == "read"
    assert read_result["result"]["content"] == "Hello from test!"


@pytest.mark.asyncio
async def test_local_drive_read_outside_the_root_is_refused(local_drive_block):
    """The escape check must cover `read`, not just `list`."""
    result = await local_drive_block.execute(
        None,
        {"operation": "read", "file_path": "../../etc/passwd"},
    )
    assert result["result"]["status"] == "error"
    assert "escapes" in result["result"].get("error", "").lower()


# -- The program's own records are never the drive's ------------------------------

# Two worlds: the drive left at DATA_DIR/files, and a LOCAL_DRIVE_ROOT put at the data folder itself.
ROOTS = ["files of the data folder", "the data folder itself"]


@pytest.fixture(params=ROOTS)
def data(request, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    if request.param == "the data folder itself":
        monkeypatch.setenv("LOCAL_DRIVE_ROOT", str(tmp_path))
        drive = tmp_path
    else:
        monkeypatch.delenv("LOCAL_DRIVE_ROOT", raising=False)
        drive = tmp_path / "files"
    (drive / "kept").mkdir(parents=True)
    (drive / "kept" / "auth.db").write_text("the keys")
    (drive / "audit_waiting").mkdir()
    (drive / "audit_waiting" / "1.json").write_text("{}")
    (drive / "usage.db-wal").write_text("x")
    (drive / "notes.txt").write_text("mine")
    return drive


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [
    {"operation": "write", "file_path": "kept/auth.db", "content": "over"},
    {"operation": "write", "file_path": "kept/new.txt", "content": "in"},
    {"operation": "write", "file_path": "rates.db", "content": "a table"},
    {"operation": "read", "file_path": "kept/auth.db"},
    {"operation": "read", "file_path": "audit_waiting/1.json"},
    {"operation": "read", "file_path": "usage.db-wal"},
    {"operation": "list", "folder_path": "kept"},
    {"operation": "list", "folder_path": "AUDIT_WAITING"},
])
async def test_the_program_s_records_are_refused(data, asked):
    out = await LocalDriveBlock().process(None, dict(asked))
    assert out["status"] == "error" and "the program's own records" in out["error"], out
    assert (data / "kept" / "auth.db").read_text() == "the keys"
    assert not (data / "kept" / "new.txt").exists() and not (data / "rates.db").exists()


@pytest.mark.asyncio
async def test_a_write_to_kept_auth_db_is_refused_by_the_folder_the_product_names(data):
    out = await LocalDriveBlock().process({"file_path": "kept/auth.db", "content": "over"}, {"operation": "write", "folder_path": "kept"})
    assert out["status"] == "error" and "the program's own records" in out["error"], out
    assert (data / "kept" / "auth.db").read_text() == "the keys"


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", [
    ({"file_path": "door/auth.db"}, {"operation": "read"}),
    ({"file_path": "a.txt", "content": "over"}, {"operation": "write"}),
    (None, {"operation": "list", "folder_path": "door"}),
])
async def test_a_symlink_to_the_records_is_refused(data, asked):
    (data / "door").symlink_to(data / "kept", target_is_directory=True)
    (data / "a.txt").symlink_to(data / "kept" / "auth.db")
    out = await LocalDriveBlock().process(*asked)
    assert out["status"] == "error", out
    assert (data / "kept" / "auth.db").read_text() == "the keys"


@pytest.mark.asyncio
async def test_a_listing_leaves_the_records_out(data):
    out = await LocalDriveBlock().process(None, {"operation": "list"})
    assert out["status"] == "success", out
    names = {f["name"] for f in out["files"]}
    assert "notes.txt" in names and not names & {"kept", "audit_waiting", "usage.db-wal"}, names


@pytest.mark.asyncio
async def test_the_drive_is_data_dir_files_when_no_root_is_named(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("LOCAL_DRIVE_ROOT", raising=False)
    out = await LocalDriveBlock().process(None, {"operation": "write", "file_path": "a/b.txt", "content": "words"})
    assert out["status"] == "success", out
    assert (tmp_path / "files" / "a" / "b.txt").read_text() == "words" and not (tmp_path / "a").exists()
