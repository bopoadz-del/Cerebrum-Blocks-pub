"""Document writer: one document form as a Word, Excel or PDF file.

A product or a model says what stands in the document, part by part; the block writes the file and gives it back with its
name, size and sha256. It writes what it is given: it adds no text, no footer and no name of its own, works nothing out, and
a figure without a source is refused. The three writers are in ``app/core/document_files.py``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import unicodedata
from typing import Any

from app.core.document_files import CONTENT_TYPES, WRITERS, read
from app.core.http_errors import UNAVAILABLE, error_kind
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock, _together

#: The most letters of a title that go into a file's name.
NAME_LIMIT = 80


def _file_name(wanted: str) -> str:
    """A name every system takes, in the title's own script."""
    name = "".join(" " if c in '<>:"/\\|?*' or unicodedata.category(c)[0] == "C" else c for c in unicodedata.normalize("NFC", wanted))
    name = re.sub(r"\s+", "-", name.strip(" .-"))[:NAME_LIMIT].strip(".-")
    return f"{name}-file" if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", name) else name or "document"


class DocumentWriterBlock(UniversalBlock):
    name = "document_writer"
    version = "1.0.0"
    description = (
        "Writes a Word, Excel or PDF file from one document form: a title, then headings, paragraphs, bullets, tables and figures with their "
        "source. Columns are as wide as their content needs, cells wrap, a table goes on over the next page with its headers, numbers stay "
        "numbers in Excel, and Arabic, Hebrew and other scripts stand rightly in the PDF. The file comes back in the answer with name, size and "
        "sha256; it is not kept here. No text is added and nothing is cut without a word."
    )
    layer = 3
    tags = ["document", "export", "word", "excel", "pdf", "report", "deterministic"]
    requires: list[str] = []
    author = "Cerebrum Team"
    default_config: dict[str, Any] = {}
    TAKES = ("title", "content", "format", "file_name", "direction")
    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": '{"title": "Site report", "format": "pdf", "content": [{"type": "heading", "text": "Deliveries"}, '
                           '{"type": "table", "headers": ["Item", "Quantity"], "rows": [["Rebar", 12.5]], "source": "delivery note 7"}, '
                           '{"type": "figures", "items": [{"name": "Concrete", "value": 128.5, "unit": "m3", "source": "delivery notes"}]}]}',
            "multiline": True,
        },
        "output": {"type": "json", "fields": [{"name": "files", "type": "json", "label": "Files"}]},
    }

    @only_what_is_said(keep=("content",))
    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        if odd := [name for name in input_data if name not in self.TAKES]:
            return {"status": "error", "error": f"there is no field {str(odd[0])[:40]!r} here; it takes {', '.join(self.TAKES)}"}
        said = _together({name: value for name, value in (params or {}).items() if name in self.TAKES}, input_data)
        try:
            formats = said.get("format")
            formats = formats if isinstance(formats, list) else [formats]
            if not formats or any(not isinstance(f, str) or f not in WRITERS for f in formats):
                raise ValueError(f"format must be one of {', '.join(WRITERS)}, or a list of them")
            wanted = said.get("file_name") or said.get("title")
            if not isinstance(wanted, str):
                raise ValueError("file_name must be text" if said.get("file_name") else "title must be text that is not empty")
            document = read(said.get("title"), said.get("content"), said.get("direction"))
            name = _file_name(re.sub(r"(?i)\.(docx|xlsx|pdf)$", "", wanted.strip()))
            files = [_told(name, f, await asyncio.to_thread(WRITERS[f], document)) for f in dict.fromkeys(formats)]
        except ImportError as missing:
            return {"status": "error", "error": f"the library that writes this file is not installed: {missing.name}", "error_kind": UNAVAILABLE}
        except (ValueError, TypeError) as wrong:
            return {"status": "error", "error": str(wrong), "error_kind": error_kind(wrong)}
        notes = [f"content[{n}]: {len(part['short_rows'])} rows have fewer cells than the table has columns; the rest is empty (rows {', '.join(map(str, part['short_rows'][:20]))})"
                 for n, part in enumerate(document["parts"]) if part.get("short_rows")]
        if document["characters_taken_out"]:
            notes.append(f"{document['characters_taken_out']} control characters, which no file can hold, were taken out of the text")
        return {"status": "success", "files": files, "direction": "rtl" if document["rtl"] else "ltr", "notes": notes}


def _told(name: str, form: str, content: bytes) -> dict[str, Any]:
    return {
        "file_name": f"{name}.{form}",
        "format": form,
        "mime_type": CONTENT_TYPES[form],
        "size": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "content_base64": base64.b64encode(content).decode("ascii"),
    }
