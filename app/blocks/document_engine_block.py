"""Document Engine Block — Platform wrapper for Parse → Reason → Map pipeline.

Canonical on-disk module for the platform wrapper. Factory CLONER / runtime
slice scanners resolve ``app.blocks.document_engine_block`` to this file
because the ``document_engine/`` package shadows ``document_engine.py``.

Exposes the document_engine block to the Cerebrum platform via:
  POST /execute { "block": "document_engine", "input": { "pdf_path": "..." } }

Integrates with platform blocks:
  - pdf  : PDF text extraction (PyMuPDF)
  - ocr  : Image / scanned PDF OCR fallback
"""

import os
import tempfile
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, Optional
from app.core.product_says import NotOpened, in_folder
from app.core.universal_base import UniversalBlock


class DocumentEngineBlock(UniversalBlock):
    """Technical document reasoning engine.

    Ingests PDF / DOCX / XLSX, runs 8 semantic reasoning pipelines,
    and outputs structured YAML/JSON consumable by schedule_engine,
    cost_engine, and risk_engine downstream blocks.
    """

    name = "document_engine"
    version = "1.1.0"
    description = ("Reads PDF, DOCX and XLSX and gives the text, tables, requirements, constraints and dates in them; a cell comes with the "
                   "currency or unit of its format. It says what is missing (a damaged file, a page that is a picture, a formula without "
                   "a result) and refuses a file that is none. A path that only the request says is opened only in the product's folder (documents_dir in the config, "
                   "DOCUMENTS_DIR, or DATA_DIR); with documents_dir or DOCUMENTS_DIR no other file is opened at all. The lead time of equipment is read "
                   "only where the document calls it one: with the words lead time in the sentence that names the equipment, or in the column of that "
                   "name, down to the end of that table (an empty row, a title, another heading); no other time is taken for one (22 weeks beside a name, a delivery, a warranty). A lead time that could be given to no "
                   "equipment stands in lead_times_not_placed. Equipment without one gets a built-in one, marked ontology_default; it goes into no "
                   "schedule, and where the document names the equipment, not_read says so with the times on its line (a month or a working day is "
                   "not converted)")
    layer = 3
    tags = ["domain", "construction", "documents", "reasoning", "scheduling"]
    requires = ["pdf", "ocr"]

    default_config = {
        "use_platform_pdf": True,
        "use_platform_ocr": True,
        "documents_dir": None,
    }
    call_config_keys = ("use_platform_pdf", "use_platform_ocr")
    one_call = True

    ui_schema = {
        "input": {
            "type": "files",
            "accept": [".pdf", ".docx", ".xlsx"],
            "placeholder": "Upload BOD, RFP, or spec documents...",
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "glossary", "type": "list", "label": "Glossary Terms"},
                {"name": "requirements", "type": "list", "label": "Requirements"},
                {"name": "constraints", "type": "list", "label": "Constraints"},
                {"name": "schedule_targets", "type": "list", "label": "Schedule Targets"},
                {"name": "equipment_specs", "type": "list", "label": "Equipment Specs"},
                {"name": "lead_times_not_placed", "type": "list", "label": "Lead Times Not Placed"},
                {"name": "risks", "type": "list", "label": "Risks"},
                {"name": "downstream", "type": "object", "label": "Downstream Feed"},
            ],
        },
        "quick_actions": [
            {"icon": "📄", "label": "Analyze BOD", "prompt": "Extract glossary, constraints, and equipment lead times from Basis of Design"},
            {"icon": "📋", "label": "Analyze RFP", "prompt": "Extract requirements, schedule targets, and risks from RFP"},
            {"icon": "📊", "label": "Schedule Feed", "prompt": "Generate procurement activities and milestones for schedule_engine"},
            {"icon": "⚠️", "label": "Risk Register", "prompt": "Extract all risks and output risk_engine feed"},
        ],
    }

    async def _parse_with_platform_pdf(self, file_path: str) -> Optional[str]:
        """Use platform PDF block for text extraction (universal connector)."""
        pdf_block = self.get_dep("pdf")
        if pdf_block is None:
            return None
        result = await pdf_block.process({"file_path": file_path})
        if result.get("status") == "success":
            return result.get("text", "")
        return None

    async def _parse_with_platform_ocr(self, file_path: str) -> Optional[str]:
        """Use platform OCR block for image/scanned PDF fallback (universal connector)."""
        ocr_block = self.get_dep("ocr")
        if ocr_block is None:
            return None
        result = await ocr_block.process({"file_path": file_path})
        if result.get("status") == "success":
            return result.get("text", "")
        return None

    def _resolve_path(self, input_data: Any, params: Dict) -> Dict[str, Optional[str]]:
        """Resolve pdf/docx/xlsx paths from input_data and params."""
        data = input_data if isinstance(input_data, dict) else {}
        raw_path = ""

        if isinstance(input_data, str):
            raw_path = input_data
        elif isinstance(input_data, dict):
            raw_path = data.get("text") or data.get("input") or ""
            # Handle uploaded bytes per type
            for key, ext in [("pdf", ".pdf"), ("docx", ".docx"), ("xlsx", ".xlsx")]:
                file_bytes = data.get(key) or data.get(f"{key}_bytes") or (data.get("bytes") if self._kind_of(data.get("bytes")) == key else None)
                if isinstance(file_bytes, bytes):
                    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as f:
                        f.write(file_bytes)
                        data[f"{key}_path"] = f.name
                    self._came_as_bytes.set((*self._came_as_bytes.get(), f.name))

        # Also accept a generic file_path and infer type from extension
        generic_path = data.get("file_path") or data.get("path") or params.get("file_path")
        if generic_path:
            raw_path = raw_path or generic_path

        ext = os.path.splitext(raw_path)[1].lower() if raw_path else ""

        file_paths = {
            "pdf": (
                data.get("pdf_path") or data.get("pdf") or params.get("pdf_path")
                or (raw_path if ext == ".pdf" else None)
            ),
            "docx": (
                data.get("docx_path") or data.get("docx") or params.get("docx_path")
                or (raw_path if ext in (".docx", ".doc") else None)
            ),
            "xlsx": (
                data.get("xlsx_path") or data.get("xlsx") or params.get("xlsx_path")
                or (raw_path if ext in (".xlsx", ".xls") else None)
            ),
        }
        return file_paths

    @staticmethod
    def _kind_of(content: Any) -> Optional[str]:
        """Which of the three these bytes are."""
        if not isinstance(content, bytes):
            return None
        if b"xl/workbook" in content:
            return "xlsx"
        return "docx" if b"word/document" in content else "pdf"

    #: The names a file can be said by.
    _WAYS = ("file_path", "path", "pdf_path", "docx_path", "xlsx_path", "pdf", "docx", "xlsx", "text", "input")

    def _one_call(self, input_data: Any, params: Dict) -> Any:
        """Which paths the program itself said, before its words and the request's are put together."""
        beside = params if isinstance(params, dict) else {}
        self._said_by_program.set(frozenset(str(beside[way]) for way in self._WAYS if isinstance(beside.get(way), (str, os.PathLike))))
        return super()._one_call(input_data, params)

    def _opened(self, path: Any) -> str:
        """The path, if it may be opened: the bytes that came with the call, a file the program itself named, or one in its
        folder. A path that only the request says is looked for in that folder and nowhere else."""
        path = str(path)
        folder = self.config.get("documents_dir") or os.environ.get("DOCUMENTS_DIR")
        if path in self._came_as_bytes.get():
            return path
        if folder:
            if Path(str(folder)).resolve() not in Path(path).resolve().parents:
                raise NotOpened("the file is not in the folder the program named")
            return path
        if path in self._said_by_program.get():
            return path
        try:
            return in_folder(path, None, None)
        except NotOpened as exc:
            if "outside" not in str(exc):
                raise
            raise NotOpened(f"{path} is outside the folder files are opened in here; name the folder with documents_dir in the config, "
                            "DOCUMENTS_DIR or DATA_DIR, or name the file itself beside the input") from None

    _said_by_program: ContextVar[frozenset] = ContextVar("cerebrum_document_paths", default=frozenset())

    #: Files made of the bytes of this call; gone when it ends.
    _came_as_bytes: ContextVar[tuple] = ContextVar("cerebrum_document_bytes", default=())

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Main entry point — run the 3-layer pipeline."""
        held = self._came_as_bytes.set(())
        try:
            return await self._read(dict(input_data) if isinstance(input_data, dict) else input_data, params)
        finally:
            for path in self._came_as_bytes.get():
                Path(path).unlink(missing_ok=True)
            self._came_as_bytes.reset(held)

    async def _read(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}

        file_paths = self._resolve_path(input_data, params)

        # A raw string that is NOT a recognised document path is an inline
        # brief: reason over it directly via a synthetic text document
        # instead of erroring (the no-file scope-extraction path).
        data = input_data if isinstance(input_data, dict) else {}
        raw_path = input_data if isinstance(input_data, str) else (data.get("text") or data.get("input") or "")
        brief_text = data.get("brief") or params.get("brief") or ""
        if not brief_text and raw_path and not any(file_paths.values()):
            known_ext = os.path.splitext(raw_path)[1].lower() in (".pdf", ".docx", ".doc", ".xlsx", ".xls")
            if not known_ext and not os.path.exists(raw_path):
                brief_text = raw_path

        if not any(file_paths.values()) and not (brief_text and brief_text.strip()):
            return {
                "status": "error",
                "error": "No input provided — pass a document (pdf/docx/xlsx) via pdf_path/docx_path/xlsx_path, or inline text via 'text'/'brief'.",
            }

        # Validate paths exist
        for ftype, fpath in file_paths.items():
            if not fpath:
                continue
            try:
                fpath = file_paths[ftype] = self._opened(fpath)
            except NotOpened as exc:
                return {"status": "error", "error": f"{ftype.upper()}: {exc}"}
            if not os.path.exists(fpath):
                return {"status": "error", "error": f"{ftype.upper()} file not found: {fpath}"}

        try:
            import yaml
        except ImportError:
            return {"status": "error", "error": "PyYAML not installed. Run: pip install pyyaml"}

        # Load config
        try:
            project_root = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
            # Prefer the migrated app/blocks/document_engine/ location.
            config_path = os.path.join(project_root, "app", "blocks", "document_engine", "config.yaml")
            if not os.path.exists(config_path):
                # Fallback to the legacy blocks/document_engine/ location.
                config_path = os.path.join(project_root, "blocks", "document_engine", "config.yaml")
            if not os.path.exists(config_path):
                config_path = os.path.join(os.path.dirname(__file__), "..", "..", "blocks", "document_engine", "config.yaml")
                config_path = os.path.abspath(config_path)

            if os.path.exists(config_path):
                with open(config_path, "r") as f:
                    full_config = yaml.safe_load(f)
                config = full_config.get("document_engine", full_config)
            else:
                config = {}
        except Exception as e:
            return {"status": "error", "error": f"Failed to load config: {e}"}

        # ------------------------------------------------------------------
        # Layer 1: Parse — use platform blocks when available, fallback to own parsers
        # ------------------------------------------------------------------
        documents = []
        parse_errors = []

        # PDF → platform pdf block → fallback to own PDFParser
        if file_paths.get("pdf"):
            pdf_path = file_paths["pdf"]
            # Decrypt-to-temp when the stored file is encrypted at rest;
            # open_plaintext is a no-op for plaintext / legacy files.
            from app.core.file_crypto import open_plaintext
            with open_plaintext(pdf_path) as pdf_plain:
                pdf_path = pdf_plain
                pdf_text = None
                from app.blocks.document_engine.parsers.pdf_parser import pdf_warnings
                try:
                    missing = pdf_warnings(pdf_path)
                except ValueError as exc:
                    return {"status": "error", "error": str(exc)}
                if self.config.get("use_platform_pdf", True):
                    pdf_text = await self._parse_with_platform_pdf(pdf_path)

                # OCR fallback for empty-text-layer PDFs (drawings, scans):
                # only pay OCR latency when the existing text really is empty.
                if (
                    self.config.get("use_platform_ocr", True)
                    and self.get_dep("ocr") is not None
                    and (pdf_text is None or len(pdf_text.strip()) < 200)
                ):
                    ocr_text = await self._parse_with_platform_ocr(pdf_path)
                    if ocr_text and len(ocr_text.strip()) > len((pdf_text or "").strip()):
                        pdf_text = ocr_text

                if pdf_text is not None:
                    try:
                        from app.blocks.document_engine.parsers.pdf_parser import PDFDocument, tables_of_lead_times
                        doc = PDFDocument(source=pdf_path, text=pdf_text, warnings=missing, lead_time_tables=tables_of_lead_times(pdf_path))
                        documents.append(doc)
                    except ImportError as e:
                        parse_errors.append(f"PDFDocument class import failed: {e}")
                else:
                    try:
                        from app.blocks.document_engine.parsers.pdf_parser import PDFParser
                        parser = PDFParser(config)
                        documents.append(parser.parse(pdf_path))
                    except ImportError as e:
                        parse_errors.append(f"PDF parser unavailable: {e}")
                    except Exception as e:
                        parse_errors.append(f"PDF parse failed: {e}")

        # DOCX → own parser (no platform block available)
        if file_paths.get("docx"):
            try:
                from app.core.file_crypto import open_plaintext
                from app.blocks.document_engine.parsers.docx_parser import DOCXParser
                parser = DOCXParser(config)
                with open_plaintext(file_paths["docx"]) as docx_plain:
                    documents.append(parser.parse(docx_plain))
            except ImportError as e:
                parse_errors.append(f"DOCX parser unavailable: {e}")
            except Exception as e:
                parse_errors.append(f"DOCX parse failed: {e}")

        # XLSX → own parser (no platform block available)
        if file_paths.get("xlsx"):
            try:
                from app.core.file_crypto import open_plaintext
                from app.blocks.document_engine.parsers.xlsx_parser import XLSXParser
                parser = XLSXParser(config)
                with open_plaintext(file_paths["xlsx"]) as xlsx_plain:
                    documents.append(parser.parse(xlsx_plain))
            except ImportError as e:
                parse_errors.append(f"XLSX parser unavailable: {e}")
            except Exception as e:
                parse_errors.append(f"XLSX parse failed: {e}")

        # Inline brief → synthetic text document (no file). PDFDocument is a
        # plain (source, text) carrier; the reasoner reads `.text` the same
        # way it reads a parsed PDF.
        if brief_text and brief_text.strip():
            try:
                from app.blocks.document_engine.parsers.pdf_parser import PDFDocument
                documents.append(PDFDocument(source="inline-brief", text=brief_text))
            except ImportError as e:
                parse_errors.append(f"PDFDocument class import failed: {e}")

        if parse_errors:  # one of the files could not be read: the rest is not the whole
            return {
                "status": "error",
                "error": "; ".join(parse_errors),
            }

        # ------------------------------------------------------------------
        # Layer 2: Reason
        # ------------------------------------------------------------------
        try:
            from app.blocks.document_engine.reasoner import DocumentReasoner
            reasoner = DocumentReasoner(config)
            reasoned = reasoner.reason(documents)
        except ImportError as e:
            return {"status": "error", "error": f"Document reasoner unavailable: {e}"}
        except Exception as e:
            return {"status": "error", "error": f"Document reasoning failed: {e}"}

        # ------------------------------------------------------------------
        # Layer 3: Map
        # ------------------------------------------------------------------
        try:
            from app.blocks.document_engine.mapper import DocumentMapper
            mapper = DocumentMapper(config)
            structured = mapper.map_to_structured(reasoned)
        except ImportError as e:
            return {"status": "error", "error": f"Document mapper unavailable: {e}"}
        except Exception as e:
            return {"status": "error", "error": f"Document mapping failed: {e}"}

        result = structured.to_dict()
        result["status"] = "success"
        result["documents_parsed"] = len(documents)

        # Surface the RAW extracted text alongside the mapper's structured
        # output. The reasoner+mapper layers throw away the source content
        # in favour of construction-ontology defaults; without this, a
        # BOQ-style xlsx upload reaches the LLM as generic equipment
        # defaults with zero rows from the actual file.
        raw_chunks: list = []
        for doc in documents:
            src = getattr(doc, "source", "") or ""
            txt = getattr(doc, "text", None)
            if txt:
                raw_chunks.append(f"--- {os.path.basename(src)} ---\n{txt}")
                continue
            sheets = getattr(doc, "sheets", None)
            if isinstance(sheets, dict):
                for sheet_name, rows in sheets.items():
                    if not rows:
                        continue
                    lines = ["\t".join(str(c) for c in row) for row in rows]
                    raw_chunks.append(
                        f"--- {os.path.basename(src)} :: {sheet_name} ---\n"
                        + "\n".join(lines)
                    )
        if raw_chunks:
            joined = "\n\n".join(raw_chunks)
            result["raw_text"] = joined[:50000]
            result["raw_text_truncated"] = len(joined) > 50000
            result["raw_text_total_chars"] = len(joined)

        result["platform_blocks_used"] = []
        if self.config.get("use_platform_pdf") and self.get_dep("pdf"):
            result["platform_blocks_used"].append("pdf")
        if self.config.get("use_platform_ocr") and self.get_dep("ocr"):
            result["platform_blocks_used"].append("ocr")
        warnings = [w for doc in documents for w in getattr(doc, "warnings", [])]
        result["complete"] = not warnings
        if warnings:
            result["parse_warnings"] = warnings
        return result
