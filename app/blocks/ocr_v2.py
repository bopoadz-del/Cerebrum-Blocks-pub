"""OCR Block v2 - Extract text from images using TypedBlock

This is the v2 implementation using the TypedBlock system with schema validation.
"""

import os
import io
import tempfile
from pathlib import Path
from typing import Any, Dict

from app.core.one_call import one_call
from app.core.typed_block import TypedBlock
from app.core.schema_registry import TextContent


class OCRBlockV2(TypedBlock):
    """Optical Character Recognition from images - v2 with schema support"""
    
    name = "ocr_v2"
    version = "2.0"
    description = (
        "Reads the text of an image, every page of it, with the EasyOCR reader. A file that cannot be read whole is an error. A file named beside the input "
        "is the product's and a request cannot change it; one named only in the request must lie under DATA_DIR. Coloured markup is looked for on the first page only."
    )
    layer = 3
    tags = ["domain", "vision", "ocr", "documents", "v2"]
    requires = []
    
    default_config = {
        "languages": ["en"],
        "preprocess": True,
        "deskew": False,
        "contrast_factor": 1.5
    }
    
    # Input: image path or dict with image info
    input_schema = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string"},
            "path": {"type": "string"},
            "url": {"type": "string"},
            "image_path": {"type": "string"}
        },
        "anyOf": [
            {"required": ["file_path"]},
            {"required": ["path"]},
            {"required": ["url"]},
            {"required": ["image_path"]}
        ]
    }
    
    # Output: TextContent schema
    output_schema = TextContent
    
    # Type declarations for orchestrator
    accepted_input_types = ["ImageContent", "FileContent"]
    produced_output_types = ["TextContent"]
    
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
        }
    }
    
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Extract text from image and return TextContent format"""
        beside = params or {}
        if isinstance(input_data, str):
            input_data = {"file_path": input_data}
        # Four names of one field: a file the product named under one is not changed under another.
        params = one_call(input_data, beside, same=(self.FILE,))

        if not isinstance(params.get("preprocess", True), bool):
            return self._error_response("preprocess must be true or false")

        image_path = params.get("file_path")
        if not image_path or not isinstance(image_path, str):
            return self._error_response("No image provided")
        if not image_path.startswith(("http://", "https://")) and not any(beside.get(name) for name in self.FILE):
            root = Path(os.getenv("DATA_DIR") or "./data").resolve()
            image_path = str((root / image_path).resolve())
            if not Path(image_path).is_relative_to(root):
                return self._error_response("the file is named only in the input and lies outside the folder of the product (DATA_DIR)")

        if image_path.startswith("http://") or image_path.startswith("https://"):
            import httpx, tempfile
            try:
                from app.core.url_guard import validate_public_url
                image_path = validate_public_url(image_path)  # SSRF guard
                async with httpx.AsyncClient(follow_redirects=False) as client:
                    resp = await client.get(image_path, timeout=30)
                    resp.raise_for_status()
                    ext = ".jpg"
                    for candidate in [".png", ".jpg", ".jpeg", ".tiff", ".bmp", ".webp"]:
                        if candidate in image_path.lower():
                            ext = candidate
                            break
                    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as f:
                        f.write(resp.content)
                        image_path = f.name
            except Exception as e:
                return self._error_response(f"Download failed: {str(e)}")

        if not os.path.exists(image_path):
            return self._error_response(f"File not found: {os.path.basename(image_path)}")

        # Decrypt-to-temp if the stored file is encrypted at rest. EasyOCR / PIL
        # need a real file on disk. No-op for plaintext / legacy files.
        from app.core.file_crypto import open_plaintext
        with open_plaintext(image_path) as image_path:
            return await self._process_image(image_path, params)

    async def _process_image(self, image_path: str, params: Dict) -> Dict:
        """Run OCR on a plaintext image path (post-decryption)."""
        try:
            pages = self._pages(image_path)
        except Exception as e:
            return self._error_response(f"the image cannot be read whole: {e}")
        preprocess = params.get("preprocess", self.config.get("preprocess", True))
        languages = params.get("languages", self.config.get("languages", ["en"]))

        # Detect coloured markup / redlines on the ORIGINAL image, before
        # preprocessing greys it out (Roadmap V2 · Epic 5). Annotated regions
        # are flagged in the result, not mangled into the extracted text.
        markup = self._detect_markup(image_path)

        # Preprocess image if enabled
        made = [page for page in pages if page != image_path]
        if preprocess:
            pages = [self._preprocess_image(page) for page in pages]
            made += pages
        
        # Try EasyOCR (pure Python, no system deps)
        try:
            import easyocr
            reader = easyocr.Reader(languages, gpu=False)
            per_page = [reader.readtext(page) for page in pages]
            results = [line for page in per_page for line in page]
            
            if not results:
                return {
                    "text": "",
                    "source": "ocr",
                    "confidence": 0,
                    "has_markup": markup["has_markup"],
                    "markup": markup,
                    "metadata": {
                        "message": "No text detected",
                        "pages": len(pages),
                        "word_count": 0,
                        "engine": "easyocr",
                        "preprocessed": preprocess,
                        "has_markup": markup["has_markup"],
                        "markup": markup
                    }
                }

            texts = [r[1] for r in results if r[1].strip()]
            confs = [r[2] for r in results]

            full_text = "\n".join(texts)
            avg_conf = sum(confs) / len(confs) if confs else 0

            # Return TextContent format
            return {
                "text": full_text,
                "source": "ocr",
                "confidence": round(avg_conf, 2),
                "has_markup": markup["has_markup"],
                "markup": markup,
                "metadata": {
                    "word_count": len(full_text.split()),
                    "pages": len(pages),
                    "pages_without_text": [n for n, page in enumerate(per_page, 1) if not page],
                    "engine": "easyocr",
                    "preprocessed": preprocess,
                    "has_markup": markup["has_markup"],
                    "markup": markup,
                    "extracted_at": self._timestamp()
                }
            }
            
        except ImportError:
            return self._error_response("EasyOCR not installed")
        except Exception as e:
            return self._error_response(f"OCR failed: {str(e)}")
        finally:  # no copy of a customer's picture stays behind
            for page in made:
                Path(page).unlink(missing_ok=True)
    
    FILE = ("file_path", "path", "url", "image_path")

    def _pages(self, image_path: str) -> list:
        """Every page of the image as its own file. A file that ends too early raises here."""
        from PIL import Image

        with Image.open(image_path) as img:
            count = getattr(img, "n_frames", 1)
            if count == 1:
                img.load()
                return [image_path]
            pages = []
            for n in range(count):
                img.seek(n)
                fd, page = tempfile.mkstemp(suffix="_page.png")
                os.close(fd)
                img.convert("RGB").save(page, "PNG")
                pages.append(page)
            return pages

    def _detect_markup(self, file_path: str) -> Dict:
        """Detect coloured markup / redlines on the input (Roadmap V2 · Epic 5).

        Run on the ORIGINAL colour image, before preprocessing converts it to
        greyscale. For PDFs the first page is rendered and checked. Returns the
        `summarize_markup` verdict (`has_markup`, `coverage`, `region_count`,
        `regions`, `caveat`). Failures degrade gracefully to "clean".
        """
        from app.core.redline import detect_redlines, summarize_markup

        clean = {
            "has_markup": False, "coverage": 0.0, "region_count": 0,
            "regions": [], "caveat": None,
        }
        try:
            from PIL import Image

            if file_path.lower().endswith(".pdf"):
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
            return summary
        except Exception:
            return clean

    def _preprocess_image(self, image_path: str) -> str:
        """Enhance image for better OCR quality"""
        from PIL import Image, ImageEnhance, ImageFilter

        img = Image.open(image_path)

        # Convert to RGB if necessary
        if img.mode in ('RGBA', 'P'):
            img = img.convert('RGB')
        
        # Resize if too small (improve effective DPI)
        min_dim = min(img.size)
        if min_dim < 1000:
            scale = 1200 / min_dim
            new_size = (int(img.width * scale), int(img.height * scale))
            img = img.resize(new_size, Image.Resampling.LANCZOS)
        
        # Convert to grayscale
        gray = img.convert('L')
        
        # Enhance contrast
        contrast_factor = self.config.get("contrast_factor", 1.5)
        enhancer = ImageEnhance.Contrast(gray)
        gray = enhancer.enhance(contrast_factor)
        
        # Sharpen
        gray = gray.filter(ImageFilter.SHARPEN)
        
        # Apply mild denoise
        gray = gray.filter(ImageFilter.MedianFilter(size=3))
        
        # Adaptive thresholding: if image is low-contrast, apply point operation
        stat = gray.getextrema()
        if stat and (stat[1] - stat[0]) < 100:
            # Low dynamic range — apply threshold
            gray = gray.point(lambda x: 0 if x < 128 else 255, '1').convert('L')
        
        # Save to temp file
        fd, temp_path = tempfile.mkstemp(suffix="_ocr.png")
        os.close(fd)
        gray.save(temp_path, "PNG")
        return temp_path
    
    def _error_response(self, message: str) -> Dict:
        """Return standardized error response"""
        return {
            "status": "error",
            "error": message,
            "text": "",
            "source": "ocr",
            "confidence": 0,
            "metadata": {
                "error": message,
                "extracted_at": self._timestamp()
            }
        }
    
    def _timestamp(self) -> str:
        """Get current ISO timestamp"""
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat()
