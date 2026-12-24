"""File Hasher Block - SHA256/MD5 hashing and file metadata extraction."""

import hashlib
import os
import mimetypes
from typing import Any, Dict, Optional
from app.core.files_root import OutsideTheFolder, in_the_folder
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind


class FileHasherBlock(UniversalBlock):
    """Generate file hashes and extract metadata."""

    name = "file_hasher"
    version = "1.0.0"
    description = (
        "SHA256/MD5 hashing and metadata extraction for files under the folder the product opens to requests "
        "(LOCAL_DRIVE_ROOT, else DATA_DIR); any other path is refused"
    )
    one_call = True
    layer = 0
    tags = ["infrastructure", "security", "hash", "metadata"]
    requires = []

    default_config = {
        "default_algorithm": "sha256",
        "chunk_size": 8192
    }

    ui_schema = {
        "input": {
            "type": "text",
            "accept": None,
            "placeholder": "/path/to/file.pdf",
            "multiline": False
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "sha256", "type": "text", "label": "SHA256"},
                {"name": "md5", "type": "text", "label": "MD5"}
            ]
        },
        "quick_actions": [
            {"icon": "#️⃣", "label": "Hash File", "prompt": "/path/to/file.pdf"},
            {"icon": "✅", "label": "Compare Files", "prompt": '{"action":"compare","file_a":"a.pdf","file_b":"b.pdf"}'}
        ]
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Route to appropriate hasher action."""
        params = params or {}
        action = params.get("action") or (input_data.get("action") if isinstance(input_data, dict) else None) or "hash"
        handlers = {
            "hash": self.hash_file,
            "metadata": self.metadata,
            "compare": self.compare,
            "health_check": self.health_check,
        }
        handler = handlers.get(action)
        if not handler:
            return {"status": "error", "error": f"Unknown action: {action}"}
        try:
            return await handler(input_data, params)
        except OutsideTheFolder as exc:
            return {"status": "error", "error": str(exc)}

    async def hash_file(self, input_data: Any, params: Dict) -> Dict:
        """Compute file hash(es)."""
        file_path = self._resolve_path(input_data, params)
        if not file_path:
            return {"status": "error", "error": "No file path provided"}

        path = in_the_folder(file_path)
        if not path.exists():
            return {"status": "error", "error": f"File not found: {file_path}"}
        if not path.is_file():
            return {"status": "error", "error": f"Path is not a file: {file_path}"}

        inside = input_data if isinstance(input_data, dict) else {}
        algorithms = params.get("algorithms") or inside.get("algorithms") or [self.config.get("default_algorithm", "sha256")]
        # A digest of a length the caller must choose (shake) is not offered.
        known = {a for a in hashlib.algorithms_available if not a.startswith("shake")}
        if not isinstance(algorithms, list) or any(a not in known for a in algorithms):
            return {"status": "error", "error": f"algorithms is a list out of: {', '.join(sorted(known))}"}
        chunk_size = self.config.get("chunk_size", 8192)
        results = {}

        hashers = {alg: hashlib.new(alg) for alg in algorithms}

        try:
            with open(path, "rb") as f:
                while chunk := f.read(chunk_size):
                    for hasher in hashers.values():
                        hasher.update(chunk)

            for alg, hasher in hashers.items():
                results[alg] = hasher.hexdigest()

            return {
                "status": "success",
                "file": str(file_path),
                "size": path.stat().st_size,
                "hashes": results
            }
        except Exception as e:
            return {"status": "error", "error": str(e), "error_kind": error_kind(e)}

    async def metadata(self, input_data: Any, params: Dict) -> Dict:
        """Extract file metadata."""
        file_path = self._resolve_path(input_data, params)
        if not file_path:
            return {"status": "error", "error": "No file path provided"}

        path = in_the_folder(file_path)
        if not path.exists():
            return {"status": "error", "error": f"File not found: {file_path}"}

        stat = path.stat()
        mime, _ = mimetypes.guess_type(str(path))

        return {
            "status": "success",
            "file": str(file_path),
            "name": path.name,
            "extension": path.suffix.lower(),
            "size": stat.st_size,
            "mime_type": mime or "application/octet-stream",
            "created": stat.st_ctime,
            "modified": stat.st_mtime,
            "is_readable": os.access(path, os.R_OK)
        }

    async def compare(self, input_data: Any, params: Dict) -> Dict:
        """Compare two files by hash."""
        file_a = params.get("file_a") or (input_data.get("file_a") if isinstance(input_data, dict) else None)
        file_b = params.get("file_b") or (input_data.get("file_b") if isinstance(input_data, dict) else None)

        if not file_a or not file_b:
            return {"status": "error", "error": "Both file_a and file_b required"}

        hash_a = await self.hash_file({"file_path": file_a}, {"algorithms": ["sha256"]})
        hash_b = await self.hash_file({"file_path": file_b}, {"algorithms": ["sha256"]})

        if hash_a.get("status") == "error":
            return hash_a
        if hash_b.get("status") == "error":
            return hash_b

        match = hash_a["hashes"].get("sha256") == hash_b["hashes"].get("sha256")
        return {
            "status": "success",
            "match": match,
            "file_a": file_a,
            "file_b": file_b,
            "hash_a": hash_a["hashes"].get("sha256"),
            "hash_b": hash_b["hashes"].get("sha256")
        }

    async def health_check(self, input_data: Any = None, params: Dict = None) -> Dict:
        """Health check for file hasher."""
        return {
            "status": "success",
            "block": self.name,
            "version": self.version,
            "algorithms_available": list(hashlib.algorithms_available)
        }

    def _resolve_path(self, input_data: Any, params: Dict) -> Optional[str]:
        return params.get("file_path") or (input_data.get("file_path") if isinstance(input_data, dict) else (str(input_data) if isinstance(input_data, str) else None))

    def get_actions(self) -> Dict[str, Any]:
        """Return all public methods for block registry."""
        return {
            "hash": self.hash_file,
            "metadata": self.metadata,
            "compare": self.compare,
            "health_check": self.health_check,
        }
