"""OCR Block - Extract text from images with Typed Schema"""

import logging
import os
import io
import tempfile
from typing import Any, Dict
from app.core.one_source import one_source
from app.core.product_says import NotOpened, in_folder
from app.core.typed_block import TypedBlock, Schema, ContentType

logger = logging.getLogger(__name__)


def _ocr_lang() -> str:
    """Tesseract language code(s). Defaults to 'eng'; set RAG_OCR_LANG to
    'ara+eng' on the production image where tesseract-ocr-ara is installed
    (FOLLOW-UP #93) so Arabic BOQ pages stop producing CMAP-less mojibake."""
    return os.getenv("RAG_OCR_LANG", "eng")


def _sniff_ocr_input(path: str):
    """``("pdf"|"image", None)`` from the file's bytes, or ``(None, problem)``.

    The extension is only a name: a text file called scan.png must not be
    "OCR'd" by a document library that happily renders plain text.
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(1024)
    except OSError as e:
        return None, f"Cannot read file: {e}"
    if not head:
        return None, "File is empty"
    if b"%PDF-" in head:
        return "pdf", None
    try:
        from PIL import Image

        with Image.open(path) as img:
            img.verify()
    except Exception:
        return None, "Not an image or PDF: content is not a format the OCR block reads"
    # What opens may still be half a picture: every page is decoded to its end.
    try:
        with Image.open(path) as img:
            for page in range(getattr(img, "n_frames", 1)):
                img.seek(page)
                img.load()
        return "image", None
    except Exception as e:
        return None, f"The image is damaged or cut, so its text would not be whole: {e}"


class OCRBlock(TypedBlock):
    """Optical Character Recognition from images with typed I/O"""
    
    name = "ocr"
    version = "2.0.0"
    description = "Extract text from images using OCR with preprocessing"
    layer = 3
    tags = ["domain", "vision", "ocr", "documents", "typed"]
    requires = []
    
    default_config = {
        "preprocess": True,
        "deskew": True,
        "contrast_factor": 1.5,
        # Set by the block's card (run()), whose input may be what a request sent: a path in it is then opened only in the
        # product's folder. A program that calls this class has seen to its path itself.
        "input_is_a_request": False,
    }

    # Image-preparation tunables a caller may set per call. The OCR language
    # is the deployment's (RAG_OCR_LANG: the tesseract packs installed).
    call_config_keys = ("preprocess", "deskew", "contrast_factor")

    SOURCES = ("file_path", "path", "url")
    
    # Type schemas for chain validation
    input_schema = Schema(
        content_type=ContentType.IMAGE,
        required_fields=["file_path"],
        optional_fields=["path", "url"],
        format_hints={"accept": [".jpg", ".jpeg", ".png", ".webp"]}
    )
    
    output_schema = Schema(
        content_type=ContentType.TEXT,
        required_fields=["text"],
        optional_fields=["confidence", "quality", "has_markup", "markup", "word_count", "engine", "preprocessed", "status"],
        format_hints={}
    )
    
    ui_schema = {
        "input": {
            "type": "image",
            "accept": [".jpg", ".jpeg", ".png", ".webp"],
            "placeholder": "Upload image to extract text...",
            "multiline": False
        },
        "output": {
            "type": "text",
            "fields": [
                {"name": "text", "type": "text", "label": "Extracted Text"},
                {"name": "confidence", "type": "percentage", "label": "Confidence"}
            ]
        },
        "quick_actions": [
            {"icon": "🔍", "label": "Extract Text", "prompt": "Extract all text from this image"},
            {"icon": "🔢", "label": "Extract Numbers", "prompt": "Extract all numbers and measurements from this image"},
            {"icon": "📋", "label": "Full OCR", "prompt": "Perform full OCR and return structured content"}
        ]
    }
    
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Extract text from image (or PDF) with preprocessing"""
        params = params or {}
        input_data = one_source(input_data, params, self.SOURCES)
        by_the_product = any(params.get(name) for name in self.SOURCES)

        # Download from URL if needed (handles bare URL strings and InputAdapter {"text": "url"} wrapping)
        url = None
        if isinstance(input_data, str) and input_data.startswith("http"):
            url = input_data
        elif isinstance(input_data, dict):
            url = input_data.get("url")
            if not url:
                raw = input_data.get("text") or input_data.get("input") or ""
                if isinstance(raw, str) and raw.startswith(("http://", "https://")):
                    url = raw
        if url is not None and not isinstance(url, str):
            return {"status": "error", "text": "", "confidence": 0, "error": "url must be a string"}

        if url:
            import httpx
            try:
                from app.core.url_guard import validate_public_url
                url = validate_public_url(url)  # SSRF guard
                async with httpx.AsyncClient(follow_redirects=False) as client:
                    response = await client.get(url, timeout=30)
                    response.raise_for_status()
                    ext = ".jpg"
                    for candidate in [".pdf", ".png", ".jpg", ".jpeg", ".tiff", ".bmp", ".webp"]:
                        if candidate in url.lower():
                            ext = candidate
                            break
                    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as f:
                        f.write(response.content)
                        input_data = f.name
            except Exception as e:
                return {"status": "error", "text": "", "confidence": 0, "error": f"Download failed: {str(e)}"}

        image_path = self._get_image_path(input_data)
        if not image_path:
            return {"status": "error", "text": "", "confidence": 0, "error": "No image provided"}
        if not isinstance(image_path, str):
            return {"status": "error", "text": "", "confidence": 0,
                    "error": f"file_path must be a string (got {type(image_path).__name__})"}

        if self.config.get("input_is_a_request") and not by_the_product and not url:
            try:
                image_path = in_folder(image_path, params, self.config)
            except NotOpened as exc:
                return {"status": "error", "text": "", "confidence": 0, "error": str(exc)}

        if not os.path.exists(image_path):
            return {"status": "error", "text": "", "confidence": 0, "error": f"File not found: {image_path}"}
        if not os.path.isfile(image_path):
            return {"status": "error", "text": "", "confidence": 0, "error": f"Not a file: {image_path}"}

        preprocess = params.get("preprocess", self.config.get("preprocess", True))
        if not isinstance(preprocess, bool):
            return {"status": "error", "text": "", "confidence": 0, "error": "preprocess must be true or false"}
        if not isinstance(self.config.get("deskew", True), bool):
            return {"status": "error", "text": "", "confidence": 0, "error": "deskew must be true or false"}
        contrast = self.config.get("contrast_factor", 1.5)
        if isinstance(contrast, bool) or not isinstance(contrast, (int, float)) or not 0.1 <= contrast <= 10:
            return {"status": "error", "text": "", "confidence": 0,
                    "error": "contrast_factor must be a number between 0.1 and 10"}

        # Decrypt-to-temp if the stored file is encrypted at rest. PIL /
        # Tesseract / PyMuPDF all need a real file on disk, so every read below
        # goes through this plaintext path. No-op for plaintext / legacy files.
        from app.core.file_crypto import open_plaintext
        with open_plaintext(image_path) as image_path:
            _, problem = _sniff_ocr_input(image_path)
            if problem:
                return {"status": "error", "text": "", "confidence": 0, "error": problem}
            return await self._process_image(image_path, params)

    async def _process_image(self, image_path: str, params: Dict) -> Dict:
        """Run OCR on a plaintext image/PDF path (post-decryption)."""
        preprocess = params.get("preprocess", self.config.get("preprocess", True))

        # Detect coloured markup / redlines BEFORE preprocessing greys the image
        # out (Roadmap V2 · Epic 5). Annotated regions are flagged, not mangled
        # into the extracted text.
        markup = self._detect_markup(image_path)

        # Detect if input is a PDF and convert pages to images
        prepare_errors: list = []
        page_images = self._prepare_images(image_path, preprocess, errors=prepare_errors)
        if not page_images:
            reason = "; ".join(prepare_errors) or "no pages produced"
            return {"status": "error", "text": "", "confidence": 0,
                    "error": f"Could not process input file: {reason}"}
        
        # Try pytesseract first, then fall back to PyMuPDF text-layer extraction.
        all_texts = []
        blank = []
        all_confs = []
        engine_used = None
        tesseract_available = True
        # Why tesseract was not used, stated in the result -- never swallowed.
        tesseract_error = None
        confidence_errors = []

        try:
            import pytesseract
            pytesseract.get_tesseract_version()  # raises if not installed
        except Exception as e:
            tesseract_available = False
            tesseract_error = f"tesseract unavailable: {type(e).__name__}: {e}"

        word_confidences = []
        if tesseract_available:
            try:
                import pytesseract
                from PIL import Image
                engine_used = "pytesseract"

                for page_no, page_img_path in enumerate(page_images, 1):
                    img = Image.open(page_img_path)
                    text = pytesseract.image_to_string(img, lang=_ocr_lang())
                    if text.strip():
                        all_texts.append(text.strip())
                    else:
                        blank.append(page_no)
                    # Capture REAL per-word confidence (Roadmap V2 · Epic 5 / 1)
                    # instead of the old hardcoded 0.85.
                    try:
                        data = pytesseract.image_to_data(
                            img, lang=_ocr_lang(), output_type=pytesseract.Output.DICT
                        )
                        for conf in data.get("conf", []):
                            try:
                                c = float(conf)
                            except (TypeError, ValueError):
                                continue
                            if c >= 0:
                                word_confidences.append(c / 100.0)
                    except Exception as e:
                        # Text was read but its confidence was not: say so
                        # rather than score the page as if it had none.
                        confidence_errors.append(
                            f"{os.path.basename(str(page_img_path))}: {type(e).__name__}: {e}"
                        )
            except Exception as e:
                tesseract_available = False
                tesseract_error = f"tesseract failed: {type(e).__name__}: {e}"
                all_texts, word_confidences, confidence_errors, blank = [], [], [], []

        if not tesseract_available:
            # Local-only fallback: PyMuPDF text extraction (text-layer PDFs only).
            # No cloud vision dependency — the OCR block stays fully on-prem.
            pdf_errors: list = []
            pdf_text = self._extract_pdf_text(image_path, errors=pdf_errors)
            if pdf_text:
                no_layer = self._pages_without_layer(image_path)
                return {
                    "status": "success",
                    "text": pdf_text,
                    "confidence": 0.95,
                    "has_markup": markup["has_markup"],
                    "markup": markup,
                    "word_count": len(pdf_text.split()),
                    "engine": "pymupdf_fallback",
                    "preprocessed": False,
                    "pages": len(page_images),
                    "pages_without_text": no_layer,
                    "note": f"{tesseract_error}; used PyMuPDF text extraction",
                    **({"warning": f"pages {no_layer} have no text layer and were not read"} if no_layer else {}),
                }
            return {
                "status": "error",
                "text": "",
                "confidence": 0,
                "error": (
                    f"{tesseract_error} and the PDF text layer could not be read: {'; '.join(pdf_errors)}"
                    if pdf_errors else
                    f"{tesseract_error} and no PDF text layer found. Install tesseract-ocr to enable local OCR."
                ),
            }

        from app.core.image_quality import summarize_ocr_quality
        quality = summarize_ocr_quality(word_confidences)
        if confidence_errors:
            quality = {**quality, "confidence_errors": confidence_errors}

        if not all_texts:
            return {
                "status": "success", "text": "", "confidence": 0,
                "quality": quality, "message": "No text detected",
                "pages": len(page_images), "pages_without_text": blank,
                "has_markup": markup["has_markup"],
                "markup": markup,
            }

        full_text = "\n".join(all_texts)

        return {
            "status": "success",
            "text": full_text,
            "confidence": quality["ocr_confidence"],
            "quality": quality,
            "has_markup": markup["has_markup"],
            "markup": markup,
            "word_count": len(full_text.split()),
            "engine": engine_used or "unknown",
            "preprocessed": preprocess,
            "pages": len(page_images),
            "pages_without_text": blank,
        }
    
    def _get_image_path(self, input_data: Any) -> str:
        """Extract image path from input"""
        if isinstance(input_data, str):
            return input_data
        elif isinstance(input_data, dict):
            return input_data.get("file_path") or input_data.get("path") or input_data.get("url")
        return None
    
    def _detect_markup(self, file_path: str, is_pdf: bool = None) -> Dict:
        """Detect coloured markup / redlines on the input (Roadmap V2 · Epic 5).

        Run on the ORIGINAL colour image, before preprocessing converts it to
        greyscale. Only the first page of a file is checked, and
        ``pages_checked`` says so. Returns the
        `summarize_markup` verdict (`has_markup`, `coverage`, `region_count`,
        `regions`, `caveat`) — annotated regions are flagged for the user, not
        merged into the extracted text. Failures degrade gracefully to "clean".
        """
        from app.core.redline import detect_redlines, summarize_markup

        clean = {
            "has_markup": False, "coverage": 0.0, "region_count": 0,
            "regions": [], "caveat": None, "pages_checked": [1],
        }
        try:
            from PIL import Image

            if is_pdf is None:
                is_pdf = _sniff_ocr_input(file_path)[0] == "pdf"
            if is_pdf:
                import fitz  # PyMuPDF
                doc = fitz.open(file_path)
                if len(doc) == 0:
                    doc.close()
                    return clean
                pix = doc.load_page(0).get_pixmap(dpi=150)
                fd, tmp = tempfile.mkstemp(suffix="_markup.png")
                os.close(fd)
                pix.save(tmp)
                doc.close()
                img = Image.open(tmp)
            else:
                img = Image.open(file_path)

            result = detect_redlines(img)
            summary = summarize_markup(result)
            summary["regions"] = result["regions"]
            summary["pages_checked"] = [1]
            return summary
        except Exception as e:
            return {**clean, "pages_checked": [], "caveat": f"markup was not checked: {type(e).__name__}"}

    def _prepare_images(self, file_path: str, preprocess: bool = True, errors: list | None = None,
                        is_pdf: bool = None) -> list:
        """Convert input to a list of image file paths (handles PDFs and images).

        A failure returns [] and appends its reason to ``errors`` so the caller
        can put it in the result."""
        from PIL import Image
        
        if is_pdf is None:
            # What the file is comes from its bytes, never from its name.
            is_pdf = _sniff_ocr_input(file_path)[0] == "pdf"
        if not is_pdf:
            # Try to open as image; if it fails, try as PDF via PyMuPDF
            try:
                with Image.open(file_path) as img:
                    pages = getattr(img, "n_frames", 1)
                    paths = [file_path]
                    if pages > 1:  # a scan of several sheets in one file: each is a page
                        paths = []
                        for page_num in range(pages):
                            img.seek(page_num)
                            fd, one = tempfile.mkstemp(suffix=f"_page{page_num + 1}.png")
                            os.close(fd)
                            (img if img.mode in ("1", "L", "RGB", "RGBA") else img.convert("RGB")).save(one, "PNG")
                            paths.append(one)
                return [self._preprocess_image(one) for one in paths] if preprocess else paths
            except Exception:
                is_pdf = True
        
        if is_pdf:
            try:
                import fitz  # PyMuPDF
                doc = fitz.open(file_path)
                images = []
                for page_num in range(len(doc)):
                    page = doc.load_page(page_num)
                    pix = page.get_pixmap(dpi=200)
                    fd, img_path = tempfile.mkstemp(suffix=f"_page{page_num + 1}.png")
                    os.close(fd)
                    pix.save(img_path)
                    if preprocess:
                        img_path = self._preprocess_image(img_path)
                    images.append(img_path)
                doc.close()
                return images
            except ImportError as e:
                logger.warning("ocr: cannot rasterise %s, PyMuPDF not importable: %s", file_path, e)
                if errors is not None:
                    errors.append(f"PDF rasteriser unavailable: {type(e).__name__}: {e}")
                return []
            except Exception as e:
                logger.warning("ocr: cannot rasterise %s as PDF: %s: %s", file_path, type(e).__name__, e)
                if errors is not None:
                    errors.append(f"not a readable image or PDF: {type(e).__name__}: {e}")
                return []
        
        return []
    
    @staticmethod
    def _pages_without_layer(file_path: str) -> list:
        import fitz  # the text just came through it
        with fitz.open(file_path) as doc:
            return [n for n, page in enumerate(doc, 1) if not page.get_text().strip()]

    def _extract_pdf_text(self, file_path: str, errors: list | None = None) -> str:
        """Extract text from a PDF using PyMuPDF (fallback when OCR is unavailable).

        A failure returns "" and appends its reason to ``errors``."""
        try:
            import fitz
            doc = fitz.open(file_path)
            text = ""
            for page in doc:
                text += page.get_text()
            doc.close()
            return text.strip()
        except Exception as e:
            logger.warning("ocr: no PDF text layer read from %s: %s: %s", file_path, type(e).__name__, e)
            if errors is not None:
                errors.append(f"{type(e).__name__}: {e}")
            return ""
    
    def _preprocess_image(self, image_path: str) -> str:
        """Enhance image for better OCR quality"""
        from PIL import Image, ImageEnhance, ImageFilter
        
        img = Image.open(image_path)
        
        # Convert to RGB if necessary
        if img.mode in ('RGBA', 'P'):
            img = img.convert('RGB')
        
        # Enlarge a small picture to about a page at 150 dpi. Its longer side is
        # the measure as well: a strip of one line enlarged by its height alone
        # has letters too big to be read right (4711 came back 4/11).
        scale = min(1200 / min(img.size), 1800 / max(img.size))
        if min(img.size) < 1000 and scale > 1:
            new_size = (int(img.width * scale), int(img.height * scale))
            img = img.resize(new_size, Image.Resampling.LANCZOS)
        
        # Convert to grayscale
        gray = img.convert('L')

        # Deskew (Roadmap V2 · Epic 5) — straighten rotated/tilted scans
        if self.config.get("deskew", True):
            try:
                from app.core.image_quality import deskew as _deskew
                gray, _angle = _deskew(gray)
            except Exception as e:
                logger.warning("ocr: deskew skipped for %s: %s: %s", image_path, type(e).__name__, e)

        # Enhance contrast
        contrast_factor = self.config.get("contrast_factor", 1.5)
        enhancer = ImageEnhance.Contrast(gray)
        gray = enhancer.enhance(contrast_factor)
        
        # Sharpen
        gray = gray.filter(ImageFilter.SHARPEN)
        
        # Apply mild denoise
        gray = gray.filter(ImageFilter.MedianFilter(size=3))
        
        # Adaptive thresholding: if image is low-contrast, apply point operation
        # to increase separation between text and background
        stat = gray.getextrema()
        if stat and (stat[1] - stat[0]) < 100:
            # Low dynamic range — apply threshold
            gray = gray.point(lambda x: 0 if x < 128 else 255, '1').convert('L')
        
        # Save to temp file
        fd, temp_path = tempfile.mkstemp(suffix="_ocr.png")
        os.close(fd)
        gray.save(temp_path, "PNG")
        return temp_path
