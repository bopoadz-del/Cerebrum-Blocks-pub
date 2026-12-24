"""Neutral secure ingestion primitives: validation, magic-byte detection, digests.

A file that was cut on its way is refused where its own form shows it: JSON that does not parse, a PDF without its end, a
ZIP (XLSX, DOCX) whose list of parts, or a part of it, is missing. Text, CSV and other types have no such mark. For them
``whole`` is None and a warning says so, unless the sender's size or digest is given with the request.
"""

from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import os
import re
import zipfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional

DEFAULT_SIZE_LIMIT_BYTES = 10 * 1024 * 1024

# Extensions that are never accepted regardless of MIME claims.
BLOCKED_EXTENSIONS: frozenset = frozenset({".exe", ".dll", ".sh", ".bat"})


class IngestionRejected(ValueError):
    """Raised when an ingestion request fails validation."""


@dataclass
class IngestionRequest:
    """Neutral ingestion request."""

    filename: str
    content_bytes: bytes
    claimed_mime: str
    tenant_id: str
    project_id: str
    source_tags: Dict[str, str] = field(default_factory=dict)
    #: What the sender says of the file; one that does not match is refused.
    expected_size: Optional[int] = None
    expected_digest: Optional[str] = None


@dataclass
class IngestionResult:
    """Neutral ingestion result."""

    ok: bool
    digest: str
    detected_mime: str
    warnings: List[str] = field(default_factory=list)
    honesty: str = "validated"
    #: True: shown to be the whole file. None: nothing shows it.
    whole: Optional[bool] = None


def _extension(filename: str) -> str:
    """Return the lower-case extension including the dot."""
    return os.path.splitext(filename or "")[1].lower()


def _detect_mime(content_bytes: bytes, filename: str) -> Optional[str]:
    """Detect MIME type from magic bytes; fall back to extension mapping."""
    ext = _extension(filename)

    # PDF
    if content_bytes.startswith(b"%PDF"):
        return "application/pdf"

    # ZIP-based formats (DOCX, XLSX)
    if content_bytes.startswith(b"PK\x03\x04"):
        if ext in {".xlsx", ".xlsm"}:
            return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if ext in {".docx", ".docm"}:
            return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        return "application/zip"

    # JSON
    if content_bytes.strip().startswith((b"{", b"[")):
        try:
            json.loads(content_bytes)
            return "application/json"
        except (ValueError, RecursionError):  # brackets begin other texts too; a file named .json is held to it in _whole
            pass

    # Plain text by extension.
    if ext in {".txt", ".text"}:
        return "text/plain"
    if ext in {".md", ".markdown"}:
        return "text/markdown"
    if ext == ".csv":
        return "text/csv"

    # Fallback to stdlib guess.
    guessed, _ = mimetypes.guess_type(filename)
    return guessed


def _extension_matches_mime(filename: str, detected_mime: Optional[str]) -> bool:
    """Return True when the filename extension is consistent with detected MIME."""
    ext = _extension(filename)
    if not ext or not detected_mime:
        return True  # Nothing to contradict.

    mapping = {
        ".txt": {"text/plain"},
        ".md": {"text/markdown", "text/plain"},
        ".csv": {"text/csv", "text/plain"},
        ".json": {"application/json", "text/plain"},
        ".xlsx": {
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/zip",
        },
        ".xlsm": {
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "application/zip",
        },
        ".pdf": {"application/pdf"},
    }
    allowed = mapping.get(ext)
    if allowed is None:
        return True  # Unknown extension cannot be mismatched.
    return detected_mime in allowed


def _whole(content_bytes: bytes, detected_mime: Optional[str]) -> Optional[bool]:
    """True when the file's own form shows it is whole, None when its type has no such mark; refused when it is not."""
    if detected_mime == "application/json":
        try:
            json.loads(content_bytes)
        except (ValueError, RecursionError) as exc:
            raise IngestionRejected(f"the JSON is cut or damaged: {exc}") from exc
        return True
    if content_bytes.startswith(b"%PDF"):
        table = re.findall(rb"startxref\s+(\d+)", content_bytes)
        if b"%%EOF" not in content_bytes[-1024:] or not table or int(table[-1]) >= len(content_bytes):
            raise IngestionRejected("the PDF is cut or damaged: its end is missing")
        return True
    if content_bytes.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(content_bytes)) as parts:
                for part in parts.infolist():
                    if not part.flag_bits & 0x1:  # an encrypted part cannot be opened without its password
                        parts.open(part).close()
        except (zipfile.BadZipFile, EOFError, OSError, ValueError, NotImplementedError) as exc:
            raise IngestionRejected(f"the {detected_mime} file is cut or damaged: {exc}") from exc
        return True
    return None


def _is_blocked_extension(filename: str) -> bool:
    return _extension(filename) in BLOCKED_EXTENSIONS


def validate(
    request: IngestionRequest,
    size_limit: int = DEFAULT_SIZE_LIMIT_BYTES,
    allow_unknown: bool = False,
) -> IngestionResult:
    """Validate an ingestion request; fail closed on any policy violation."""
    warnings: List[str] = []

    if not request.filename:
        raise IngestionRejected("filename is required")
    if request.content_bytes is None:
        raise IngestionRejected("content_bytes is required")

    if _is_blocked_extension(request.filename):
        raise IngestionRejected(
            f"blocked extension for filename {request.filename!r}"
        )

    if len(request.content_bytes) > size_limit:
        raise IngestionRejected(
            f"content size {len(request.content_bytes)} exceeds limit {size_limit}"
        )

    detected_mime = _detect_mime(request.content_bytes, request.filename)

    if detected_mime is None and not allow_unknown:
        raise IngestionRejected("unable to detect content type")

    if detected_mime and not _extension_matches_mime(request.filename, detected_mime):
        warnings.append(
            f"extension/mime mismatch: detected {detected_mime}, "
            f"claimed {request.claimed_mime}"
        )

    digest = hashlib.sha256(request.content_bytes).hexdigest()
    if request.expected_size is not None and len(request.content_bytes) != request.expected_size:
        raise IngestionRejected(f"the file is not whole: {len(request.content_bytes)} bytes came of {request.expected_size}")
    if request.expected_digest is not None and digest != request.expected_digest.strip().lower():
        raise IngestionRejected("the file is not the one that was sent: its digest differs")

    whole = _whole(request.content_bytes, detected_mime)
    if request.expected_size is not None or request.expected_digest is not None:
        whole = True
    if whole is None:
        warnings.append(
            f"whether the file is whole cannot be told: {detected_mime or 'its type'} has no end that shows it; "
            "give expected_size or expected_digest"
        )

    return IngestionResult(
        ok=True,
        digest=digest,
        detected_mime=detected_mime or request.claimed_mime or "application/octet-stream",
        warnings=warnings,
        honesty="validated",
        whole=whole,
    )
