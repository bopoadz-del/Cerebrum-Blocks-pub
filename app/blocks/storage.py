"""Storage Block - File storage with multiple backends"""

from app.core.universal_base import UniversalBlock
from typing import Dict, Any, List, Optional
import base64
import binascii
import hashlib
import json
import os
import re
import secrets
import time
from contextvars import ContextVar
from pathlib import Path

import aiofiles

#: The folder of this call, where the program named one below the block's own.
_FOLDER: ContextVar[Optional[str]] = ContextVar("cerebrum_storage_folder", default=None)


class StorageBlock(UniversalBlock):
    """
    Storage Block - Unified file storage
    Backends: ``local`` (files under ``data_dir``) and ``memory`` (the memory
    block, in-process and TTL-bound). Content is text, or bytes sent as base64
    with ``encoding='base64'``; retrieve returns text, or base64 for binary.

    The folder is the program's: ``data_dir`` in the config, else ``DATA_DIR``/storage.
    Beside the input it may name a folder below that one, for one customer say; a
    request names none. Every ``store`` is a file of its own: two customers who keep
    the same text have two files, and one deleting hers leaves the other's.
    """
    
    name = "storage"
    version = "1.1.0"
    description = "Keeps files, text or bytes, in the program's folder (data_dir beside the input names one below it, per customer say) or in memory for an hour; each stored file has an id of its own"
    requires = ["config"]
    layer = 2  # Core layer
    tags = ["storage", "files", "core"]
    default_config = {
        "backend": "local",
        "data_dir": "./data/storage"
    }
    call_config_keys = ("backend",)

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['store', 'retrieve', 'delete', 'exists', 'list'], 'default': 'store'}],
        'quick_actions': [],
    }
    
    #: Ids minted by ``store``: ``file_`` + 16 hex digits of a random number.
    _FILE_ID = re.compile(r"^file_[0-9a-f]{16}$")
    ACTIONS = ("store", "retrieve", "delete", "exists", "list")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('list',)
    BACKENDS = ("local", "memory")

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        self.memory_block = None

    @property
    def backend(self) -> str:
        return str(self.config.get("backend") or "local")

    @property
    def data_dir(self) -> str:
        return _FOLDER.get() or self._own_folder()

    def _own_folder(self) -> str:
        given = str(self.config.get("data_dir") or "")
        if given and given != self.default_config["data_dir"]:
            return given
        kept = os.environ.get("DATA_DIR")
        return os.path.join(kept, "storage") if kept else "./data/storage"

    def _folder_of_call(self, inside: Any, beside: Any) -> Optional[str]:
        """The folder the program named for this call. ValueError where a request names one, or it is outside the block's own."""
        if inside is not None and inside != beside:
            raise ValueError("data_dir is the program's to say, not the request's")
        if beside is None:
            return None
        own = Path(self._own_folder()).resolve()
        folder = (own / str(beside)).resolve()
        if folder != own and own not in folder.parents:
            raise ValueError(f"data_dir must be a folder below the block's own ({own}); set that one with data_dir in the config or DATA_DIR")
        return str(folder)

    @staticmethod
    def _refuse(message: str, **extra) -> Dict[str, Any]:
        return {"status": "error", "error": message, **extra}

    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Storage operations"""
        params = params if isinstance(params, dict) else {}
        input_data, problem = self.input_object(
            input_data, 'pass {"content": ...} to store text')
        if problem:
            return self._refuse(problem)
        action = params.get("action") or input_data.get("action") or "store"
        if action not in self.ACTIONS:
            return self._refuse(
                f"Unknown action: {action!r}. Valid actions: {', '.join(self.ACTIONS)}"
            )
        if self.backend not in self.BACKENDS:
            return self._refuse(
                f"Unsupported storage backend {self.backend!r}; "
                f"supported: {', '.join(self.BACKENDS)}"
            )

        try:
            folder = self._folder_of_call(input_data.get("data_dir"), params.get("data_dir"))
        except ValueError as exc:
            return self._refuse(str(exc))
        if folder and self.backend == "memory":
            return self._refuse("the memory backend has no folders: leave data_dir out, or use the local backend")
        held = _FOLDER.set(folder)
        try:
            return await self._act(action, input_data)
        finally:
            _FOLDER.reset(held)

    async def _act(self, action: str, input_data: Dict) -> Dict:
        if action == "store":
            return await self._store(input_data)
        if action == "list":
            prefix = input_data.get("prefix", "")
            if not isinstance(prefix, str):
                return self._refuse("prefix must be a string")
            return await self._list(prefix)

        file_id = input_data.get("file_id")
        if not isinstance(file_id, str) or not file_id:
            return self._refuse(f"{action} requires 'file_id' (the id returned by store)")
        if not self._FILE_ID.match(file_id):
            return self._refuse(
                f"invalid file_id {file_id!r}: expected the id returned by store "
                "(file_ followed by 16 hex digits)"
            )
        if action == "retrieve":
            return await self._retrieve(file_id)
        if action == "delete":
            return await self._delete(file_id)
        return await self._exists(file_id)

    # -- memory backend -----------------------------------------------------

    def _memory(self):
        if self.memory_block is None:
            self.memory_block = self.resolve_block("memory")
        return self.memory_block

    async def _memory_call(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        memory = self._memory()
        if memory is None:
            raise RuntimeError("memory backend selected but no memory block is available")
        envelope = await memory.execute(payload)
        if not isinstance(envelope, dict):
            raise RuntimeError("memory block returned a non-object response")
        if envelope.get("status") == "error":
            result = envelope.get("result") or {}
            raise RuntimeError(f"memory block error: {result.get('error') or result}")
        result = envelope.get("result", envelope)
        return result if isinstance(result, dict) else {}

    # -- encoding -----------------------------------------------------------

    @staticmethod
    def _content_bytes(data: Dict) -> Any:
        content = data.get("content")
        encoding = data.get("encoding") or "utf-8"
        if content is None:
            raise ValueError("store requires 'content' (text, or base64 with encoding='base64')")
        if isinstance(content, bytes):
            return content
        if not isinstance(content, str):
            raise ValueError(
                f"content must be a string (got {type(content).__name__}); "
                "serialise structured data first"
            )
        if encoding == "base64":
            try:
                return base64.b64decode(content, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError(f"content is not valid base64: {exc}") from exc
        if encoding != "utf-8":
            raise ValueError("encoding must be 'utf-8' or 'base64'")
        return content.encode("utf-8")

    @staticmethod
    def _content_out(raw: bytes) -> Dict[str, Any]:
        try:
            return {"content": raw.decode("utf-8"), "encoding": "utf-8"}
        except UnicodeDecodeError:
            return {"content": base64.b64encode(raw).decode("ascii"), "encoding": "base64"}

    # -- actions ------------------------------------------------------------

    async def _store(self, data: Dict) -> Dict:
        """Store a file"""
        try:
            raw = self._content_bytes(data)
        except ValueError as exc:
            return self._refuse(str(exc))
        filename = data.get("filename") or "unnamed"
        if not isinstance(filename, str):
            return self._refuse("filename must be a string")
        metadata = data.get("metadata") or {}
        if not isinstance(metadata, dict):
            return self._refuse("metadata must be an object")

        file_id = f"file_{secrets.token_hex(8)}"
        stored_at = time.time()
        record = {"filename": filename, "metadata": metadata, "stored_at": stored_at,
                  "size": len(raw)}

        if self.backend == "local":
            os.makedirs(self.data_dir, exist_ok=True)
            file_path = os.path.join(self.data_dir, file_id)
            async with aiofiles.open(file_path, "wb") as f:
                await f.write(raw)
            async with aiofiles.open(os.path.join(self.data_dir, f"{file_id}.meta"), "w") as f:
                await f.write(json.dumps(record))
        else:
            try:
                await self._memory_call({
                    "action": "set",
                    "key": f"storage:{file_id}",
                    "value": {**record,
                              "content": base64.b64encode(raw).decode("ascii")},
                    "ttl": 3600,
                })
            except RuntimeError as exc:
                return self._refuse(str(exc))

        return {
            "stored": True,
            "file_id": file_id,
            "backend": self.backend,
            "filename": filename,
            "size": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "stored_at": stored_at,
            **({} if self.backend == "local" else {"kept": "in memory only, for one hour at most: gone when this program ends"}),
        }

    async def _retrieve(self, file_id: str) -> Dict:
        """Retrieve a file"""
        if self.backend == "local":
            file_path = os.path.join(self.data_dir, file_id)
            if not os.path.isfile(file_path):
                return self._refuse("file_not_found", file_id=file_id)
            async with aiofiles.open(file_path, "rb") as f:
                raw = await f.read()
            record: Dict[str, Any] = {}
            meta_path = os.path.join(self.data_dir, f"{file_id}.meta")
            if os.path.exists(meta_path):
                async with aiofiles.open(meta_path, "r") as f:
                    record = json.loads(await f.read())
        else:
            try:
                result = await self._memory_call({"action": "get", "key": f"storage:{file_id}"})
            except RuntimeError as exc:
                return self._refuse(str(exc))
            if not result.get("hit"):
                return self._refuse("file_not_found", file_id=file_id)
            record = result.get("value") or {}
            raw = base64.b64decode(record.get("content") or "")

        return {
            "file_id": file_id,
            **self._content_out(raw),
            "filename": record.get("filename", "unnamed"),
            "metadata": record.get("metadata", {}),
            "stored_at": record.get("stored_at"),
            "size": len(raw),
        }

    async def _delete(self, file_id: str) -> Dict:
        """Delete a file"""
        if self.backend == "local":
            file_path = os.path.join(self.data_dir, file_id)
            meta_path = os.path.join(self.data_dir, f"{file_id}.meta")
            deleted = False
            if os.path.isfile(file_path):
                os.remove(file_path)
                deleted = True
            if os.path.exists(meta_path):
                os.remove(meta_path)
            return {"deleted": deleted, "file_id": file_id}
        try:
            result = await self._memory_call({"action": "delete", "key": f"storage:{file_id}"})
        except RuntimeError as exc:
            return self._refuse(str(exc))
        return {"deleted": bool(result.get("deleted")), "file_id": file_id}

    async def _exists(self, file_id: str) -> Dict:
        """Check if file exists"""
        if self.backend == "local":
            return {"exists": os.path.isfile(os.path.join(self.data_dir, file_id)),
                    "file_id": file_id}
        try:
            result = await self._memory_call({"action": "exists", "key": f"storage:{file_id}"})
        except RuntimeError as exc:
            return self._refuse(str(exc))
        return {"exists": bool(result.get("exists")), "file_id": file_id}

    async def _list(self, prefix: str = "") -> Dict:
        """List files"""
        if self.backend == "local":
            if not os.path.isdir(self.data_dir):
                return {"files": [], "count": 0}
            files = sorted(
                f for f in os.listdir(self.data_dir)
                if self._FILE_ID.match(f) and f.startswith(prefix)
            )
            return {"files": files, "count": len(files)}
        try:
            result = await self._memory_call({"action": "keys"})
        except RuntimeError as exc:
            return self._refuse(str(exc))
        files = sorted(
            k[len("storage:"):] for k in result.get("keys") or []
            if isinstance(k, str) and k.startswith("storage:")
            and k[len("storage:"):].startswith(prefix)
        )
        return {"files": files, "count": len(files)}

    def health(self) -> Dict[str, Any]:
        """Health check"""
        h = {"name": self.name, "version": self.version}
        h["backend"] = self.backend
        h["data_dir"] = self.data_dir
        return h
