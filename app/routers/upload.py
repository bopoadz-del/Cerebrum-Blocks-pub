import logging
import os
import shutil
import sqlite3
import sys
import uuid
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

from app.dependencies import get_block_instance, require_api_key
from app.core.places import remember_upload
from app.core.trust_scope import server_scope

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_UPLOAD_SIZE = int(os.getenv("MAX_UPLOAD_SIZE", "10485760"))  # 10MB
ALLOWED_UPLOAD_EXTENSIONS = {
    ".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp",
    ".txt", ".md", ".csv", ".json", ".xml",
    ".mp3", ".mp4", ".wav", ".webm",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"
}

# Each extension maps to MIME prefixes that python-magic may legitimately return.
# OOXML files (docx/xlsx/pptx) are detected as zip archives by libmagic; doc/xls/ppt
# as the legacy OLE compound. We allow application/octet-stream for ambiguous cases.
_EXT_MIME_PREFIXES = {
    ".pdf": ("application/pdf",),
    ".jpg": ("image/jpeg",),
    ".jpeg": ("image/jpeg",),
    ".png": ("image/png",),
    ".gif": ("image/gif",),
    ".webp": ("image/webp",),
    ".txt": ("text/",),
    ".md": ("text/",),
    ".csv": ("text/", "application/csv"),
    ".json": ("application/json", "text/"),
    ".xml": ("application/xml", "text/xml", "text/"),
    ".doc": ("application/msword", "application/x-ole", "application/CDFV2"),
    ".docx": ("application/zip", "application/vnd.openxmlformats", "application/octet-stream"),
    ".xls": ("application/vnd.ms-excel", "application/x-ole", "application/CDFV2"),
    ".xlsx": ("application/zip", "application/vnd.openxmlformats", "application/octet-stream"),
    ".ppt": ("application/vnd.ms-powerpoint", "application/x-ole", "application/CDFV2"),
    ".pptx": ("application/zip", "application/vnd.openxmlformats", "application/octet-stream"),
    ".mp3": ("audio/", "application/octet-stream"),
    ".mp4": ("video/mp4", "audio/mp4"),
    ".wav": ("audio/",),
    ".webm": ("video/webm", "audio/webm"),
}

if sys.platform == "win32":
    # python-magic on Windows frequently segfaults when the libmagic DLL is
    # missing/incompatible. Disabling MIME detection keeps the upload router
    # importable and the rest of the test suite runnable.
    _mime_detector = None
    logger.warning("python-magic disabled on Windows; MIME validation unavailable")
else:
    try:
        import magic  # python-magic, requires libmagic
        _mime_detector = magic.Magic(mime=True)
    except Exception as exc:  # ImportError, libmagic missing, etc.
        _mime_detector = None
        logger.warning("python-magic unavailable, MIME validation disabled: %s", exc)


def _detect_mime(head: bytes) -> Optional[str]:
    if _mime_detector is None or not head:
        return None
    try:
        return _mime_detector.from_buffer(head)
    except Exception as exc:
        logger.warning("MIME detection failed, skipping check: %s", exc)
        return None


def _mime_matches_extension(detected: str, ext: str) -> bool:
    prefixes = _EXT_MIME_PREFIXES.get(ext)
    if not prefixes:
        return True  # extension already passed allowlist; no prefix mapping = skip check
    return any(detected.startswith(p) for p in prefixes)


DATA_DIR = os.getenv("DATA_DIR", "./data")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except (PermissionError, OSError) as exc:
    import tempfile
    fallback = tempfile.gettempdir()
    logger.warning(
        "DATA_DIR=%s not writable (%s). Falling back to ephemeral %s — "
        "uploaded files will not persist across restarts.",
        DATA_DIR, exc, fallback,
    )
    DATA_DIR = fallback


@router.post("/upload")
async def upload_v1(file: UploadFile = File(...), auth: dict = Depends(require_api_key)):
    """File upload endpoint (v1 API).

    Accepts validated files and stores them. Returns URL for processing.
    """
    try:
        # Validate file size up-front (UploadFile is buffered; seek to end + tell)
        file.file.seek(0, 2)
        file_size = file.file.tell()
        file.file.seek(0)
        if file_size > MAX_UPLOAD_SIZE:
            raise HTTPException(status_code=413, detail=f"File too large. Max size: {MAX_UPLOAD_SIZE} bytes")

        # Validate and sanitize filename
        original_name = (file.filename or "unknown").strip()
        if not original_name or original_name in (".", ".."):
            raise HTTPException(status_code=400, detail="Invalid filename")

        # Prevent path traversal
        original_name = os.path.basename(original_name.replace("\\", "/"))
        _, ext = os.path.splitext(original_name.lower())
        if ext not in ALLOWED_UPLOAD_EXTENSIONS:
            raise HTTPException(status_code=400, detail=f"File type '{ext}' not allowed")

        # MIME sniff first 4KB to verify the bytes match the claimed extension.
        # Skipped silently if python-magic / libmagic unavailable (logged at startup).
        head = file.file.read(4096)
        file.file.seek(0)
        detected_mime = _detect_mime(head)
        if detected_mime and not _mime_matches_extension(detected_mime, ext):
            logger.warning(
                "upload rejected: ext=%s but detected MIME=%s (filename=%s)",
                ext, detected_mime, original_name,
            )
            raise HTTPException(
                status_code=400,
                detail=f"File contents do not match extension '{ext}' (detected: {detected_mime})",
            )

        # Generate unique filename
        file_id = str(uuid.uuid4())[:8]
        filename = f"{file_id}_{original_name}"
        filepath = os.path.join(DATA_DIR, filename)

        # Save uploaded file
        with open(filepath, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        # whose it is, so that the same key can name it to a block afterwards, and no other key can
        try:
            remember_upload(filepath, server_scope(auth)["tenant_id"])
        except (OSError, sqlite3.Error) as exc:
            logger.warning("upload: whose file it is could not be written down (%s); no block will open it by its path", exc)

        # Return URL and server path for chain processing
        base_url = os.getenv("API_BASE_URL", "https://cerebrum-platform-api.onrender.com")
        return {
            "url": f"{base_url}/static/{filename}",
            "filename": original_name,
            "stored_as": filename,
            "file_path": filepath,
            "size": file_size
        }
    except HTTPException:
        raise
    except Exception:
        logger.exception("upload failed")
        raise HTTPException(status_code=500, detail="Upload failed")


@router.post("/v1/upload")
async def upload_v1_endpoint(file: UploadFile = File(...), auth: dict = Depends(require_api_key)):
    """File upload endpoint (v1 API alias)."""
    return await upload_v1(file, auth)


# ---------------------------------------------------------------------------
# Reading documents
# ---------------------------------------------------------------------------

class IngestResponse(BaseModel):
    """What was read. Nothing in it is judged: which sentence is a requirement, a risk or a date is the reader's to say."""

    status: str
    documents_parsed: int
    platform_blocks_used: List[str]
    output: Dict[str, Any]


_INGEST_EXTENSIONS = (".pdf", ".docx", ".xlsx", ".doc", ".xls")


async def _read_documents(uploads: List[Optional[UploadFile]]) -> Dict[str, Any]:
    """Each file's whole text by the ``pdf`` block, which reads PDF, Word and Excel. A row of a Word or Excel table is a line of the
    text with a tab between its cells. What a file leaves out (a page without text, a formula without a result) stands in
    ``parse_warnings``; a file that cannot be read is refused by its name."""
    given = [upload for upload in uploads if upload is not None]
    if not given:
        raise HTTPException(400, "No valid files provided. Upload at least one PDF/DOCX/XLSX")
    names = [os.path.basename((upload.filename or "unknown").strip().replace("\\", "/")) for upload in given]
    for name in names:
        ext = os.path.splitext(name.lower())[1]
        if ext not in _INGEST_EXTENSIONS:
            raise HTTPException(400, f"File type '{ext}' not supported for ingest")

    documents, warnings = [], []
    for upload, name in zip(given, names):
        path = os.path.join(DATA_DIR, f"{uuid.uuid4().hex[:8]}_{name}")
        try:
            with open(path, "wb") as buffer:
                shutil.copyfileobj(upload.file, buffer)
            read = await get_block_instance("pdf").process({}, {"file_path": path})
        finally:
            try:
                os.remove(path)
            except OSError as exc:
                logger.warning("ingest: the copy %s could not be taken away: %s", path, exc)
        if read.get("status") != "success":
            raise HTTPException(422, f"{name}: {read.get('error') or 'the file could not be read'}")
        documents.append({"filename": name, **{k: read[k] for k in ("text", "pages", "total_chars", "engine", "incomplete", "pages_without_text") if k in read}})
        if read.get("incomplete"):
            warnings.append(f"{name}: {read['incomplete']}")

    text = "\n\n".join(f"--- {d['filename']} ---\n{d['text']}" for d in documents)
    return {
        "documents": documents,
        "raw_text": text,
        "raw_text_total_chars": len(text),
        "complete": not warnings,
        "parse_warnings": warnings,
    }


@router.post("/ingest", response_model=IngestResponse)
@router.post("/ingest-via-block", response_model=IngestResponse)
async def ingest(
    pdf: Optional[UploadFile] = File(None, description="PDF document (BOD, spec, drawing)"),
    docx: Optional[UploadFile] = File(None, description="Word document (RFP, contract)"),
    xlsx: Optional[UploadFile] = File(None, description="Excel file (schedule template, BOQ)"),
    output_format: str = "json",
    auth: dict = Depends(require_api_key),
):
    """The whole text of a PDF, a Word and an Excel file, their tables in it, as JSON or YAML.

    Both paths give the same answer. The files are not kept.

    NOTE: not consumed by the SPA today (the SPA uses `/upload` then
    `/v1/execute`). Direct API or programmatic callers only.
    """
    try:
        output = await _read_documents([pdf, docx, xlsx])
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("ingest failed")
        raise HTTPException(status_code=500, detail="Ingest failed") from exc

    count = len(output["documents"])
    if output_format == "yaml":
        import yaml
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(
            content=yaml.safe_dump(output, sort_keys=False, allow_unicode=True),
            media_type="application/x-yaml",
            headers={"X-Documents-Parsed": str(count)},
        )
    return {"status": "success", "documents_parsed": count, "platform_blocks_used": ["pdf"], "output": output}
