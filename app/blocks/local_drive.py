"""Local Drive Block - sandboxed local filesystem access.

All paths are resolved relative to LOCAL_DRIVE_ROOT, else the folder ``files``
of DATA_DIR (itself defaulting to ./data), and confined to it. The block
cannot read, write, or list anything outside that directory — absolute paths
and ``..`` segments that would escape the root are rejected.

The program's own records are never the drive's, wherever the root is put: a
folder named ``kept`` or ``audit_waiting``, and a database file (``*.db`` and
its -wal, -shm and -journal), are refused, and a listing leaves them out.

A folder the product names beside the input (``folder_path``) is the whole
drive for that call: a request may name a place inside it, never one outside.
"""

import os
import time
import uuid
from typing import Any, Dict, Optional

from app.core.one_call import NotOneCall, one_call
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind


def _root() -> str:
    """The directory this block is confined to (resolved at call time)."""
    root = os.path.realpath(
        os.getenv("LOCAL_DRIVE_ROOT") or os.path.join(os.getenv("DATA_DIR") or "./data", "files")
    )
    try:
        os.makedirs(root, exist_ok=True)
    except OSError:
        pass
    return root


def _safe_path(requested: str) -> Optional[str]:
    """Resolve ``requested`` inside the drive root.

    Returns the absolute path when it stays within the root, or None when the
    request would escape it. The request is treated as relative to the root;
    leading slashes are stripped and the realpath check catches ``..`` escapes
    and (on Windows) drive-absolute paths.
    """
    root = _root()
    rel = (requested or ".").lstrip("/\\")
    target = os.path.realpath(os.path.join(root, rel))
    if target == root or target.startswith(root + os.sep):
        return target
    return None


_RECORD_FOLDERS = ("kept", "audit_waiting")
_DATABASE_ENDINGS = (".db", ".db-wal", ".db-shm", ".db-journal")


def _a_record(name: str) -> bool:
    """A folder or file of the program's own records: never read, written or listed through the drive."""
    low = name.lower()
    return low in _RECORD_FOLDERS or low.endswith(_DATABASE_ENDINGS)


def _records_in(target: str) -> Optional[str]:
    """The first part of ``target``, under the root, that is the program's own records; None when it holds none."""
    rel = os.path.relpath(target, _root())
    return next((part for part in rel.split(os.sep) if part not in (".", "") and _a_record(part)), None)


def _write_whole(target: str, content: str) -> None:
    """The new text is written beside the file and then takes its place, so a write that fails leaves the old one."""
    data = content.encode("utf-8")
    beside = os.path.join(os.path.dirname(target), f".{uuid.uuid4().hex}.part")
    try:
        with open(beside, "wb") as f:
            f.write(data)
        for left in range(100, -1, -1):
            try:
                os.replace(beside, target)
                return
            except PermissionError:  # on Windows while another call reads or replaces it
                if not left:
                    raise
                time.sleep(0.02)
    finally:
        if os.path.exists(beside):
            os.remove(beside)


class LocalDriveBlock(UniversalBlock):
    """Local filesystem operations, confined to a configured root directory."""

    name = "local_drive"
    version = "1.1"
    description = ("Sandboxed local filesystem access: list, read, write files under LOCAL_DRIVE_ROOT, else "
                   "DATA_DIR/files. The program's own records (kept/, audit_waiting/, *.db) are refused and never listed")
    layer = 4
    tags = ["integration", "storage", "local"]
    requires = []

    ui_schema = {
        "input": {
            "type": "file",
            "accept": ["*/*"],
            "placeholder": "Browse local files...",
            "multiline": False
        },
        "output": {
            "type": "list",
            "fields": [
                {"name": "files", "type": "array", "label": "Files"},
                {"name": "path", "type": "text", "label": "Path"}
            ]
        },
        "quick_actions": [
            {"icon": "📁", "label": "Browse Local", "prompt": "List local files"}
        ]
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """List, read, or write files within the configured drive root."""
        ours = {k: v for k, v in (params or {}).items() if k != "input"}
        if isinstance(input_data, str):  # what is given is the place itself
            name = "folder_path" if ours.get("operation", "list") == "list" else "file_path"
            asked: Dict[str, Any] = {name: input_data}
        elif input_data is None or isinstance(input_data, dict):
            asked = dict(input_data or {})
        else:
            return {"status": "error", "error": f"input must be a path or an object (got {type(input_data).__name__})"}
        # The product's folder is its limit, not one more field: a request may ask for a place inside it.
        same = (("folder_path", "path"), ("operation", "action"))
        try:
            said = one_call(None, ours, same=same)
            within = said.pop("folder_path", None)
            asked = one_call(asked, None, same=same)
            place = asked.pop("folder_path", None)
            fields = one_call(asked, said)
        except NotOneCall as exc:
            return {"status": "error", "error": str(exc)}
        operation = fields.get("operation", "list")
        if operation not in ("list", "read", "write"):
            return {"status": "error", "error": f"unknown operation {str(operation)[:40]!r}: list, read or write"}
        if any(p is not None and not isinstance(p, str) for p in (within, place, fields.get("file_path"))):
            return {"status": "error", "error": "a path must be text"}
        limit_to = _safe_path(within) if within else _root()
        if limit_to is None:
            return {"status": "error", "operation": operation, "error": f"Path escapes the allowed directory: {within}"}
        path = place or within or "."
        for wanted in (within, place, fields.get("file_path")):
            target = _safe_path(wanted) if wanted else None
            record = _records_in(target) if target else None
            if record:
                return {"status": "error", "operation": operation,
                        "error": f"{wanted} is refused: {record} holds the program's own records, which are not the drive's"}
            if within and wanted and (target is None or not (target == limit_to or target.startswith(limit_to + os.sep))):
                return {"status": "error", "operation": operation,
                        "error": f"Path escapes the allowed directory: {wanted} is not in the folder the product named"}

        try:
            if operation == "write":
                requested = fields.get("file_path") or place or ""
                target = _safe_path(requested)
                if target is None:
                    return {"status": "error", "operation": "write",
                            "error": f"Path escapes the allowed directory: {requested}"}
                content = fields.get("content")
                if not requested or os.path.isdir(target):
                    return {"status": "error", "operation": "write", "error": "file_path must name a file"}
                if not isinstance(content, str):
                    return {"status": "error", "operation": "write", "error": "content is required, as text"}
                os.makedirs(os.path.dirname(target), exist_ok=True)
                _write_whole(target, content)
                return {"status": "success", "operation": "write",
                        "file_path": requested, "bytes_written": os.path.getsize(target)}

            elif operation == "read":
                requested = fields.get("file_path") or path
                target = _safe_path(requested)
                if target is None:
                    return {"status": "error", "operation": "read",
                            "error": f"Path escapes the allowed directory: {requested}"}
                if not os.path.isfile(target):
                    return {"status": "error", "operation": "read",
                            "error": f"Not a file: {requested}"}
                with open(target, "r", encoding="utf-8", newline="") as f:
                    content = f.read()
                return {"status": "success", "operation": "read",
                        "file_path": requested, "content": content}

            else:
                target = _safe_path(path)
                if target is None:
                    return {"status": "error", "operation": "list",
                            "error": f"Path escapes the allowed directory: {path}"}
                if not os.path.isdir(target):
                    return {"status": "error", "operation": "list",
                            "path": path, "error": f"Not a directory: {path}"}
                # Caller-tunable cap (default 500). The old hardcoded 20-cap
                # silently truncated every directory listing, so the sidebar
                # only ever showed the first ~20 entries alphabetically and
                # the user reported "doesn't show all the documents".
                try:
                    limit = int(fields.get("limit", 500))
                except (TypeError, ValueError):
                    limit = 500
                limit = max(1, min(limit, 10000))

                entries = []
                unreadable = 0
                with os.scandir(target) as it:
                    for entry in it:
                        if _a_record(entry.name):
                            continue
                        try:
                            stat = entry.stat()
                            entries.append({
                                "name": entry.name,
                                "is_folder": entry.is_dir(),
                                "size_bytes": stat.st_size if entry.is_file() else 0,
                                "modified": int(stat.st_mtime),
                            })
                        except OSError:
                            unreadable += 1
                # Folders first, then alpha (matches the Google Drive ordering).
                entries.sort(key=lambda e: (not e["is_folder"], e["name"].lower()))
                total = len(entries)
                entries = entries[:limit]
                return {
                    "status": "success",
                    "operation": "list",
                    "path": path,
                    "files": entries,
                    "total": total,
                    "count": len(entries),
                    "truncated": total > len(entries),
                    **({"unreadable": unreadable} if unreadable else {}),
                }
        except Exception as e:
            return {"status": "error", "error": str(e), "error_kind": error_kind(e)}
