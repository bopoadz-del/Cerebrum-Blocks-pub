"""pdf / ocr / image: what a file IS comes from its bytes, and every input
the block cannot honour is a refusal by name.

Document libraries are permissive: PyMuPDF opens a plain-text file as a
"document" and renders it, so a .txt handed to pdf or ocr used to come back
as a successful extraction. The image block ran its full analysis for any
operation name, and answered detect_objects with an empty detection list
when no detector was installed.
"""

import io
import zipfile

from pathlib import Path

import pytest
from PIL import Image

from app.blocks.image import ImageBlock
from app.blocks.ocr import OCRBlock
from app.blocks.pdf import PDFBlock
from tests.blocks.test_marker import _pdf


@pytest.fixture(autouse=True)
def _the_product_names_its_folder(monkeypatch):
    """A request's file is opened only in the folder the product names; these files lie in the repository and in tmp_path."""
    monkeypatch.setattr("app.blocks.pdf.PDFBlock.default_config", {"files_dir": Path(__file__).anchor})
    monkeypatch.setattr("app.blocks.image.ImageBlock.default_config", {"files_dir": Path(__file__).anchor})


@pytest.fixture
def text_file(tmp_path):
    path = tmp_path / "notes.txt"
    path.write_text("Concrete grade C30, cover 40 mm.\n" * 20)
    return path


@pytest.fixture
def png_file(tmp_path):
    path = tmp_path / "photo.png"
    Image.new("RGB", (64, 48), color="red").save(path)
    return path


def _docx_bytes(text):
    import docx

    buf = io.BytesIO()
    document = docx.Document()
    document.add_paragraph(text)
    document.save(buf)
    return buf.getvalue()


# ── pdf ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_pdf_refuses_a_text_file(text_file):
    env = await PDFBlock().execute({"file_path": str(text_file)}, {})
    assert env["status"] == "error"
    assert "Not a PDF" in env["result"]["error"]


@pytest.mark.asyncio
async def test_pdf_refuses_an_image_named_pdf(tmp_path, png_file):
    disguised = tmp_path / "scan.pdf"
    disguised.write_bytes(png_file.read_bytes())
    env = await PDFBlock().execute({"file_path": str(disguised)}, {})
    assert env["status"] == "error"
    assert "Not a PDF" in env["result"]["error"]


@pytest.mark.parametrize("content, fragment", [
    (b"", "empty"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600, "Legacy binary Office"),
])
@pytest.mark.asyncio
async def test_pdf_refuses_unreadable_kinds(tmp_path, content, fragment):
    path = tmp_path / "file.xls"
    path.write_bytes(content)
    env = await PDFBlock().execute({"file_path": str(path)}, {})
    assert env["status"] == "error"
    assert fragment in env["result"]["error"]


@pytest.mark.asyncio
async def test_pdf_refuses_a_zip_that_is_not_an_office_document(tmp_path):
    path = tmp_path / "bundle.docx"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("readme.txt", "not a document")
    env = await PDFBlock().execute({"file_path": str(path)}, {})
    assert env["status"] == "error"
    assert "not a .docx or .xlsx" in env["result"]["error"]


@pytest.mark.asyncio
async def test_pdf_reads_a_docx_by_content_whatever_its_name(tmp_path):
    path = tmp_path / "upload.bin"
    path.write_bytes(_docx_bytes("Bill of quantities, section 2"))
    env = await PDFBlock().execute({"file_path": str(path)}, {})
    assert env["status"] == "success", env
    assert env["result"]["engine"] == "python-docx"
    assert "Bill of quantities" in env["result"]["text"]


@pytest.mark.asyncio
async def test_pdf_reads_raw_bytes_through_execute(tmp_path):
    env = await PDFBlock().execute(_pdf(["Raw bytes page"]), {})
    assert env["status"] == "success", env
    assert "Raw bytes page" in env["result"]["text"]


@pytest.mark.asyncio
async def test_pdf_reads_a_real_pdf(tmp_path):
    path = tmp_path / "doc.pdf"
    path.write_bytes(_pdf(["Specification page one"]))
    env = await PDFBlock().execute({"file_path": str(path)}, {})
    assert env["status"] == "success", env
    assert "Specification page one" in env["result"]["text"]


@pytest.mark.parametrize("payload", [{"file_path": 12}, {"url": ["http://x"]}])
@pytest.mark.asyncio
async def test_pdf_refuses_non_string_locations(payload):
    result = await PDFBlock().process(payload, {})
    assert result["status"] == "error"


# ── ocr ──────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ocr_refuses_a_text_file(text_file):
    env = await OCRBlock().execute({"file_path": str(text_file)}, {})
    assert env["status"] == "error"
    assert "Not an image or PDF" in env["result"]["error"]


@pytest.mark.parametrize("params, fragment", [
    ({"contrast_factor": "high"}, "contrast_factor"),
    ({"contrast_factor": 0}, "contrast_factor"),
    ({"preprocess": "yes"}, "preprocess"),
    ({"deskew": 1}, "deskew"),
])
@pytest.mark.asyncio
async def test_ocr_tunables_are_validated(png_file, params, fragment):
    env = await OCRBlock().execute({"file_path": str(png_file)}, params)
    assert env["status"] == "error"
    assert fragment in env["result"]["error"]


@pytest.mark.asyncio
async def test_ocr_missing_file_is_refused():
    env = await OCRBlock().execute({"file_path": "/nonexistent/scan.png"}, {})
    assert env["status"] == "error"
    assert "File not found" in env["result"]["error"]


def test_ocr_has_no_decorative_language_setting():
    # The OCR language is RAG_OCR_LANG (the installed tesseract packs);
    # a "languages" setting that nothing read is gone, not pretended.
    assert "languages" not in OCRBlock.default_config
    assert set(OCRBlock.call_config_keys) == {"preprocess", "deskew", "contrast_factor"}


# ── image ────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_image_refuses_an_unknown_operation(png_file):
    env = await ImageBlock().execute(str(png_file), {"operation": "generate"})
    assert env["status"] == "error"
    assert "Unknown operation" in env["result"]["error"]


@pytest.mark.asyncio
async def test_image_detection_without_a_detector_is_an_error(png_file, monkeypatch):
    from app.blocks import image as image_mod

    monkeypatch.setattr(image_mod, "_yolo_available", lambda: False)
    env = await ImageBlock().execute(str(png_file), {"operation": "detect_objects"})
    assert env["status"] == "error"
    assert env["result"]["available"] is False


@pytest.mark.asyncio
async def test_image_missing_file_is_refused():
    env = await ImageBlock().execute({"file_path": "/nonexistent/photo.png"}, {"operation": "metadata"})
    assert env["status"] == "error"
    assert "File not found" in env["result"]["error"]


@pytest.mark.asyncio
async def test_image_refuses_a_file_that_is_not_an_image(text_file):
    env = await ImageBlock().execute({"file_path": str(text_file)}, {"operation": "metadata"})
    assert env["status"] == "error"
    assert "Not an image" in env["result"]["error"]


@pytest.mark.asyncio
async def test_image_refuses_a_bad_conf_threshold(png_file):
    env = await ImageBlock().execute(str(png_file), {"operation": "detect_objects", "conf_threshold": "high"})
    assert env["status"] == "error"
    assert "conf_threshold" in env["result"]["error"]


@pytest.mark.asyncio
async def test_image_metadata_still_reads_a_real_image(png_file):
    env = await ImageBlock().execute(str(png_file), {"operation": "metadata"})
    assert env["status"] == "success", env
    assert env["result"]["width"] == 64 and env["result"]["height"] == 48


def test_a_file_schema_takes_raw_bytes_and_refuses_empty_content():
    from app.core.typed_block import ContentType, Schema

    schema = Schema(content_type=ContentType.FILE, required_fields=["file_path"])
    assert schema.validate_data(b"%PDF-1.4 ...")["valid"] is True
    assert schema.validate_data(b"")["valid"] is False
    assert schema.validate_data({"path": "x"})["valid"] is False


def test_the_input_adapter_keeps_raw_bytes_raw_only_for_file_blocks():
    from app.core.input_adapter import adapt_input

    assert adapt_input(b"%PDF-1.4", PDFBlock()) == b"%PDF-1.4"
    assert adapt_input(b"\x89PNG", ImageBlock()) == {"data": b"\x89PNG"}


@pytest.mark.asyncio
async def test_pdf_refuses_empty_raw_bytes_through_execute():
    env = await PDFBlock().execute(b"", {})
    assert env["status"] == "error"


def test_ocr_markup_and_pages_follow_the_content_not_the_name(tmp_path):
    """A PDF whose name says .png is still rendered as a PDF: its redline is
    found and its pages are rasterised, with no is_pdf hint from the caller."""
    import fitz

    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Drawing note")
    page.draw_rect(fitz.Rect(100, 200, 400, 400), color=(1, 0, 0), fill=(1, 0, 0))
    path = tmp_path / "scan.png"
    doc.save(str(path))
    block = OCRBlock()
    assert block._detect_markup(str(path))["has_markup"] is True
    assert len(block._prepare_images(str(path), False)) == 1
