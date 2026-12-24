"""Capture Block — Any client pushes images, get structured data back.

Pipeline:
  Image → OCR (Tesseract ara+eng) → Raw Text → LLM Structuring → Vector DB

Only a whole image leaves this block, and only one the product names or one in the product's folder. A reading that was cut
is no reading: it is refused, or the answer says how much was read.
"""

import os
import io
import uuid
import json
import tempfile
import base64
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime, timezone

from app.core.universal_base import UniversalBlock
from app.core.typed_block import TypedBlock, Schema, ContentType
from app.core.http_errors import error_kind
from app.core.http_errors import UNAVAILABLE
from app.core.one_call import NotOneCall
from app.core.product_says import NotOpened, in_folder, product_source


def _looks_like_path(text: str) -> bool:
    """A path, not base64 content: a data address or a long run of base64 names no file."""
    if text.startswith("data:") or len(text) > 4096:
        return False
    return text.startswith(("/", "\\", "~", ".")) or "." in os.path.basename(text) or ":" in text[:3] or os.path.exists(text)


def _image_problem(path: str) -> Tuple[Optional[str], Optional[str]]:
    """(why this file is no whole image, what of it stays unread). The bytes decide, not the name."""
    from PIL import Image

    try:
        with Image.open(path) as img:
            frames = getattr(img, "n_frames", 1)
            img.load()
    except OSError as exc:
        cut = "truncated" in str(exc).lower()
        return ("the image file is cut: a part of the picture is missing" if cut else "the file is not an image; nothing of it was read or sent"), None
    except Exception:  # noqa: BLE001 - a decoder's own errors: the bytes are no image it can read
        return "the file is not an image that can be read; nothing of it was read or sent", None
    return None, f"page 1 of {frames} was read" if frames > 1 else None


def _cut_reading(text: str) -> Dict[str, Any]:
    return {"status": "error", "partial_text": text,
            "error": f"the model's reading was cut at its length limit after {len(text)} characters; it is not the whole image"}


class CaptureBlock(TypedBlock):
    """Universal capture block: image → OCR → AI → structured data → vector store."""

    name = "capture"
    version = "1.0.0"
    description = "Receive images from any client, OCR extract, AI structure, vector store"
    layer = 3
    tags = ["capture", "ocr", "vision", "ai", "multimodal", "knowledge"]
    requires = ["vector_search"]

    input_schema = Schema(
        content_type=ContentType.IMAGE,
        required_fields=[],
        optional_fields=["image", "file_path", "bytes", "base64", "source", "user_id", "capture_id"],
        format_hints={"accept": [".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"]}
    )

    output_schema = Schema(
        content_type=ContentType.JSON,
        # ocr, structure and search answer with fields of their own
        required_fields=["status"],
        optional_fields=["capture_id", "raw_text", "clean_text", "summary", "text", "results", "incomplete", "stored", "entities", "tags", "language_detected", "ocr_confidence", "ocr_engine", "memory_id"],
        format_hints={}
    )

    accepted_input_types = ["Image", "ImageContent", "File"]
    produced_output_types = ["Text", "JSON", "CaptureResult"]

    default_config = {
        "ocr_languages": "ara+eng",
        "ocr_engine": "tesseract",
        "llm_provider": "kimi",
        "kimi_vision_model": os.getenv("KIMI_VISION_MODEL", "moonshot-v1-8k-vision-preview"),
        "vector_db_url": os.getenv("VECTOR_DB_URL", "http://localhost:8001"),
        "store_captures": True,
        "capture_collection": "cerebrum_captures",
    }
    # said beside the input, or in it, for one call; where the vector database and the model are is the deployment's
    call_config_keys = ("ocr_languages", "ocr_engine", "store_captures", "capture_collection")

    ui_schema = {
        "input": {
            "type": "image",
            "accept": [".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"],
            "placeholder": "Upload or push an image to capture and structure...",
            "multiline": False,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "capture_id", "type": "text", "label": "Capture ID"},
                {"name": "raw_text", "type": "text", "label": "OCR Raw Text"},
                {"name": "entities", "type": "json", "label": "Entities"},
                {"name": "tags", "type": "array", "label": "Tags"},
                {"name": "summary", "type": "text", "label": "Summary"},
                {"name": "clean_text", "type": "text", "label": "Clean Text"},
            ],
        },
        "quick_actions": [
            {"icon": "📸", "label": "Capture Image", "prompt": "Capture and structure this image"},
            {"icon": "🔍", "label": "OCR Only", "prompt": "Extract raw text only"},
            {"icon": "🧠", "label": "AI Structure", "prompt": "Structure captured text into entities and summary"},
        ],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self._ensure_dirs()

    def _ensure_dirs(self):
        d = os.getenv("DATA_DIR", "./data")
        self.capture_dir = os.path.join(d, "captures")
        os.makedirs(self.capture_dir, exist_ok=True)

    # ── Public API ─────────────────────────────────────────────────────────────

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Main entry: accepts image path, bytes, or dict with file info."""
        params = params or {}
        fields = input_data if isinstance(input_data, dict) else {}
        action = params.get("action") or fields.get("action") or "capture"
        beside, params = params, {**fields, **params}
        if params.get("vector_db_url") is not None:
            return {"status": "error", "error": "vector_db_url is set for the deployment (VECTOR_DB_URL), not in a call"}
        if not isinstance(self._setting(params, "store_captures"), bool):
            return {"status": "error", "error": "store_captures must be true or false"}
        if self._setting(params, "ocr_engine") not in ("tesseract", "easyocr"):
            return {"status": "error", "error": "ocr_engine is tesseract or easyocr"}

        if action == "capture":
            return await self._capture(input_data, params, beside)
        elif action == "ocr":
            return await self._ocr_only(input_data, params, beside)
        elif action == "structure":
            return await self._structure_text(input_data, params)
        elif action == "search":
            return await self._search_captures(input_data, params)
        else:
            return {"status": "error", "error": f"Unknown action: {action}"}

    def _setting(self, params: Dict, name: str) -> Any:
        """A setting as this call says it, else as the block is set."""
        return params[name] if params.get(name) is not None else self.config.get(name, self.default_config[name])

    async def _capture(self, input_data: Any, params: Dict, beside: Dict) -> Dict:
        """Full pipeline: image → vision/OCR → structure → store."""
        # 1. Resolve image
        try:
            image_path = await self._resolve_image(input_data, beside)
        except (NotOpened, NotOneCall) as exc:
            return {"status": "error", "error": str(exc)}
        except ValueError:
            image_path = None
        if not image_path or not os.path.exists(image_path):
            return {
                "status": "error",
                "error": (
                    "No valid image provided. Pass one of: 'image', 'file_path', "
                    "'bytes', or 'base64'."
                ),
            }
        problem, unread = _image_problem(image_path)
        if problem:
            return {"status": "error", "error": problem}

        capture_id = params.get("capture_id") or self._generate_id()
        source = params.get("source", "unknown")
        user_id = params.get("user_id", "anonymous")

        # Prefer Kimi Vision when an API key is available.
        kimi_key = os.getenv("KIMI_API_KEY", "") or os.getenv("MOONSHOT_API_KEY", "")
        if kimi_key:
            vision_result = await self._vision_with_kimi(image_path, params)
            if vision_result.get("status") == "error":
                return vision_result
            result = {
                "status": "success",
                "capture_id": capture_id,
                "source": source,
                "user_id": user_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "raw_text": vision_result.get("raw_text", ""),
                "clean_text": vision_result.get("clean_text", ""),
                "entities": vision_result.get("entities", []),
                "tags": vision_result.get("tags", []),
                "summary": vision_result.get("summary", ""),
                "language_detected": vision_result.get("language", "unknown"),
                "ocr_engine": "kimi-vision",
                "ocr_confidence": vision_result.get("confidence"),
                "image_path": image_path,
            }
        else:
            # 2. OCR
            ocr_result = await self._run_ocr(image_path, params)
            if ocr_result.get("status") == "error":
                return ocr_result
            raw_text = ocr_result.get("text", "")

            # 3. LLM structuring
            structured = await self._structure_with_llm(raw_text, params)
            if structured.get("status") == "error":
                return structured

            # 4. Build result
            result = {
                "status": "success",
                "capture_id": capture_id,
                "source": source,
                "user_id": user_id,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "raw_text": raw_text,
                "clean_text": structured.get("clean_text", raw_text),
                "entities": structured.get("entities", []),
                "tags": structured.get("tags", []),
                "summary": structured.get("summary", ""),
                "language_detected": structured.get("language", "unknown"),
                "ocr_engine": ocr_result.get("engine", "unknown"),
                "ocr_confidence": ocr_result.get("confidence", 0),
                "image_path": image_path,
                **({"incomplete": structured["incomplete"]} if structured.get("incomplete") else {}),
            }
        if unread:
            result["incomplete"] = "; ".join(filter(None, (unread, result.get("incomplete"))))

        # 5. Vector store
        if self._setting(params, "store_captures"):
            stored_id = await self._store_in_vector_db(capture_id, result, self._setting(params, "capture_collection"))
            result["memory_id"] = stored_id
            result["stored"] = stored_id is not None

        return result

    async def _ocr_only(self, input_data: Any, params: Dict, beside: Dict) -> Dict:
        try:
            image_path = await self._resolve_image(input_data, beside)
        except ValueError as exc:
            return {"status": "error", "error": str(exc)}
        if not image_path or not os.path.exists(image_path):
            return {"status": "error", "error": "No valid image provided"}
        problem, unread = _image_problem(image_path)
        if problem:
            return {"status": "error", "error": problem}
        answer = await self._run_ocr(image_path, params)
        return {**answer, "incomplete": unread} if unread and answer.get("status") == "success" else answer

    async def _structure_text(self, input_data: Any, params: Dict) -> Dict:
        text = input_data if isinstance(input_data, str) else params.get("text") or params.get("input")
        if not isinstance(text, str) or not text.strip():
            return {"status": "error", "error": "text is required"}
        structured = await self._structure_with_llm(text, params)
        if structured.get("status") == "error":
            return structured
        return {"status": "success", **structured}

    async def _search_captures(self, input_data: Any, params: Dict) -> Dict:
        query = input_data if isinstance(input_data, str) else params.get("query") or params.get("text")
        if not isinstance(query, str) or not query.strip():
            return {"status": "error", "error": "query is required"}
        return await self._search_vectors(query, params)

    # ── Image resolution ───────────────────────────────────────────────────────

    async def _resolve_image(self, input_data: Any, beside: Optional[Dict] = None) -> Optional[str]:
        """Turn input into a local file path. A path the product says beside the input is opened where it is; one that only
        the input names is opened in the product's folder alone."""
        beside = beside or {}
        mine = product_source(input_data, beside, ("file_path", "bytes", "base64", "image"))

        def named(path: str) -> str:
            if not mine:
                return in_folder(path, beside, self.config)
            if os.path.exists(path):
                return path
            raise NotOpened(f"File not found: {path}")

        input_data = mine or input_data
        if isinstance(input_data, str):
            return named(input_data) if _looks_like_path(input_data) else self._save_base64(input_data)
        elif isinstance(input_data, bytes):
            return self._save_bytes(input_data)
        elif isinstance(input_data, dict):
            if input_data.get("file_path"):
                return named(input_data["file_path"])
            if input_data.get("bytes"):
                return self._save_bytes(input_data["bytes"])
            if input_data.get("base64"):
                return self._save_base64(input_data["base64"])
            if input_data.get("image"):
                img = input_data["image"]
                if isinstance(img, str):
                    return named(img) if _looks_like_path(img) else self._save_base64(img)
                elif isinstance(img, bytes):
                    return self._save_bytes(img)
        return None

    def _save_bytes(self, data: bytes, ext: str = ".png") -> str:
        fid = self._generate_id()
        path = os.path.join(self.capture_dir, f"{fid}{ext}")
        with open(path, "wb") as f:
            f.write(data)
        return path

    def _save_base64(self, b64data: str, ext: str = ".png") -> str:
        # Strip data URI prefix if present
        if "," in b64data:
            b64data = b64data.split(",", 1)[1]
        raw = base64.b64decode(b64data, validate=True)
        return self._save_bytes(raw, ext)

    def _generate_id(self) -> str:
        return str(uuid.uuid4())[:8]

    # ── OCR ────────────────────────────────────────────────────────────────────

    async def _run_ocr(self, image_path: str, params: Dict) -> Dict:
        languages = params.get("languages") or self._setting(params, "ocr_languages")
        engine = self._setting(params, "ocr_engine")

        if engine == "tesseract":
            return await self._ocr_tesseract(image_path, languages)
        else:
            return await self._ocr_easyocr(image_path, languages.split("+") if "+" in languages else [languages])

    async def _ocr_tesseract(self, image_path: str, languages: str) -> Dict:
        try:
            import pytesseract
            from PIL import Image

            img = Image.open(image_path)
            # Convert to RGB if necessary
            if img.mode in ("RGBA", "P"):
                img = img.convert("RGB")

            # Preprocess for better OCR
            gray = img.convert("L")

            text = pytesseract.image_to_string(gray, lang=languages)
            data = pytesseract.image_to_data(gray, lang=languages, output_type=pytesseract.Output.DICT)

            confs = [int(c) for c in data["conf"] if int(c) > 0]
            avg_conf = sum(confs) / len(confs) if confs else 0

            return {
                "status": "success",
                "text": text.strip(),
                "confidence": round(avg_conf / 100, 2),  # Tesseract confidence 0-100
                "engine": "tesseract",
                "languages": languages,
                "word_count": len(text.split()),
            }
        except ImportError:
            return {"status": "error", "error": "pytesseract not installed. Run: pip install pytesseract pillow"}
        except Exception as e:
            return {"status": "error", "error": f"Tesseract OCR failed: {str(e)}"}

    async def _ocr_easyocr(self, image_path: str, languages: List[str]) -> Dict:
        try:
            import easyocr
            reader = easyocr.Reader(languages, gpu=False)
            results = reader.readtext(image_path)

            if not results:
                return {"status": "success", "text": "", "confidence": 0, "engine": "easyocr"}

            texts = [r[1] for r in results if r[1].strip()]
            confs = [r[2] for r in results]
            full_text = "\n".join(texts)
            avg_conf = sum(confs) / len(confs) if confs else 0

            return {
                "status": "success",
                "text": full_text,
                "confidence": round(avg_conf, 2),
                "engine": "easyocr",
                "languages": languages,
                "word_count": len(full_text.split()),
            }
        except ImportError:
            return {"status": "error", "error": "easyocr not installed"}
        except Exception as e:
            return {"status": "error", "error": f"EasyOCR failed: {str(e)}"}

    # ── Vision (Kimi) ────────────────────────────────────────────────────────

    async def _vision_with_kimi(self, image_path: str, params: Dict) -> Dict:
        import httpx
        from app.core.llm_config import _llm_config

        cfg = _llm_config()  # Kimi (Moonshot), OpenAI-compatible
        api_key = os.getenv(cfg["env_key"], "") if cfg["env_key"] else ""
        if not api_key:
            return {"status": "error", "error": "Kimi API key not configured (set KIMI_API_KEY)", "error_kind": UNAVAILABLE}

        model = self.config.get("kimi_vision_model", "moonshot-v1-8k-vision-preview")

        try:
            with open(image_path, "rb") as f:
                image_bytes = f.read()
            image_b64 = base64.b64encode(image_bytes).decode("utf-8")
        except Exception as e:
            return {"status": "error", "error": f"Failed to read image: {str(e)}"}

        ext = os.path.splitext(image_path)[1].lower()
        media_type_map = {
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".png": "image/png",
            ".gif": "image/gif",
            ".webp": "image/webp",
            ".bmp": "image/bmp",
        }
        media_type = media_type_map.get(ext, "image/jpeg")

        system_prompt = (
            "You are a structured data extraction engine. "
            "Analyze the provided image and output ONLY valid JSON. "
            "No markdown, no explanation, just JSON."
        )
        user_prompt = (
            "Describe the image in detail and extract structured data. "
            "Return JSON with exactly these keys:\n"
            "- raw_text: any text visible in the image (OCR result)\n"
            "- clean_text: cleaned, properly formatted text\n"
            "- summary: one-sentence summary of the image content\n"
            "- entities: list of {\"type\": \"person|org|location|date|amount|other\", \"value\": \"...\"}\n"
            "- tags: list of relevant keywords (5-10 tags)\n"
            "- language: detected primary language (ar, en, mixed)\n"
            "- confidence: estimated confidence 0-1"
        )

        # OpenAI-compatible vision content (Kimi/Moonshot): image_url data URI.
        payload = {
            "model": model,
            "max_tokens": 4096,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{media_type};base64,{image_b64}"},
                        },
                        {"type": "text", "text": user_prompt},
                    ],
                },
            ],
        }

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        try:
            async with httpx.AsyncClient(timeout=120) as client:
                resp = await client.post(cfg["url"], headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                text_content = data["choices"][0]["message"].get("content", "") or ""
                if data["choices"][0].get("finish_reason") == "length":
                    return _cut_reading(text_content)
                parsed = self._safe_parse_json(text_content)
                if not isinstance(parsed, dict) or not parsed:
                    return {"status": "error", "error": "the model's reply holds no JSON object; nothing was read from this image"}
                return {
                    "status": "success",
                    "raw_text": parsed.get("raw_text", ""),
                    "clean_text": parsed.get("clean_text", ""),
                    "summary": parsed.get("summary", ""),
                    "entities": parsed.get("entities", []),
                    "tags": parsed.get("tags", []),
                    "language": parsed.get("language", "unknown"),
                    "confidence": parsed.get("confidence"),
                }
        except httpx.HTTPStatusError as e:
            return {"status": "error", "error": f"Kimi Vision API error: {e.response.status_code} {e.response.text}"}
        except Exception as e:
            return {"status": "error", "error": f"Kimi Vision failed: {str(e)}"}

    # ── LLM Structuring ────────────────────────────────────────────────────────

    async def _structure_with_llm(self, raw_text: str, params: Dict) -> Dict:
        """Send raw OCR text to LLM for entity extraction, tagging, summarization."""
        provider = params.get("llm_provider", self.config.get("llm_provider", "kimi"))
        max_chars = params.get("max_chars", 4000)
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
            return {"status": "error", "error": "max_chars must be a positive whole number"}
        truncated = raw_text[:max_chars]

        system_prompt = (
            "You are a structured data extraction engine. "
            "Take raw OCR text (possibly Arabic + English mixed) and output ONLY valid JSON. "
            "No markdown, no explanation, just JSON."
        )
        user_prompt = f"""Extract from the following OCR text:

---
{truncated}
---

Return JSON with exactly these keys:
- clean_text: cleaned, properly formatted text
- summary: one-sentence summary
- entities: list of {{"type": "person|org|location|date|amount|other", "value": "..."}}
- tags: list of relevant keywords (5-10 tags)
- language: detected primary language (ar, en, mixed)
"""
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        response = await self._llm_chat(messages, provider)
        if response.get("status") == "error":
            return response
        parsed = self._safe_parse_json(response.get("content") or "")
        if not isinstance(parsed, dict) or not parsed:
            return {"status": "error", "error": "the model's reply holds no JSON object; nothing was structured"}
        if len(raw_text) > max_chars:
            parsed["incomplete"] = f"only the first {max_chars} of {len(raw_text)} characters were read (max_chars)"
        return parsed

    async def _llm_chat(self, messages: List[Dict], provider: str = "kimi") -> Dict:
        import httpx
        from app.core.llm_config import _llm_config

        cfg = _llm_config()  # Kimi (Moonshot), OpenAI-compatible — the only provider
        api_key = os.getenv(cfg["env_key"], "") if cfg["env_key"] else ""
        if not api_key:
            return {"status": "error", "error": "Kimi API key not configured (set KIMI_API_KEY)", "error_kind": UNAVAILABLE}
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": cfg["default_model"],
            "messages": messages,
            "temperature": 0.2,
        }
        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(cfg["url"], headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            if data["choices"][0].get("finish_reason") == "length":
                return _cut_reading(data["choices"][0]["message"].get("content") or "")
            return {
                "content": data["choices"][0]["message"]["content"],
                "model": cfg["default_model"],
                "provider": "kimi",
                "tokens": data.get("usage", {}).get("total_tokens", 0),
            }

    # ── Vector Store ───────────────────────────────────────────────────────────

    async def _store_in_vector_db(self, capture_id: str, capture_result: Dict, collection: Optional[str] = None) -> Optional[str]:
        vector_block = self.get_dep("vector_search")
        collection = collection or self.config.get("capture_collection", "cerebrum_captures")
        content = capture_result.get("clean_text", "") or capture_result.get("raw_text", "")
        metadata = {
            "capture_id": capture_id,
            "source": capture_result.get("source", "unknown"),
            "ocr_engine": capture_result.get("ocr_engine", "unknown"),
            "tags": json.dumps(capture_result.get("tags", [])),
        }

        if vector_block:
            try:
                result = await vector_block.process(
                    {"documents": [content], "metadatas": [metadata], "ids": [capture_id]},
                    {"operation": "add", "collection": collection},
                )
                if result.get("status") == "success":
                    return capture_id
            except Exception:
                pass

        # Fallback HTTP
        return await self._store_chroma_http(capture_id, content, metadata, collection)

    async def _store_chroma_http(self, doc_id: str, document: str, metadata: Dict, collection: str) -> Optional[str]:
        import httpx
        db_url = self.config.get("vector_db_url", "")
        if not db_url:
            return None
        try:
            payload = {
                "collection": collection,
                "documents": [document],
                "metadatas": [metadata],
                "ids": [doc_id],
            }
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(f"{db_url}/api/v1/collections/add", json=payload)
                if resp.status_code == 200:
                    return doc_id
        except Exception:
            pass
        return None

    async def _search_vectors(self, query: str, params: Dict) -> Dict:
        vector_block = self.get_dep("vector_search")
        collection = params.get("collection") or self._setting(params, "capture_collection")
        n_results = params.get("n_results", 5)

        if vector_block:
            try:
                result = await vector_block.process(
                    query,
                    {"operation": "search", "collection": collection, "n_results": n_results},
                )
                if result.get("status") == "success":
                    return {"status": "success", "results": result.get("results", [])}
            except Exception:
                pass

        # Fallback HTTP
        import httpx
        db_url = self.config.get("vector_db_url", "")
        if not db_url:
            return {"status": "error", "error": "Vector DB not configured", "error_kind": UNAVAILABLE}
        try:
            payload = {"collection": collection, "query": query, "n_results": n_results}
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(f"{db_url}/api/v1/collections/query", json=payload)
                if resp.status_code == 200:
                    return {"status": "success", "results": resp.json().get("results", [])}
        except Exception as e:
            return {"status": "error", "error": str(e), "error_kind": error_kind(e)}
        return {"status": "error", "error": "Search failed"}

    # ── Helpers ────────────────────────────────────────────────────────────────

    def _safe_parse_json(self, text: str) -> Dict:
        """Extract and parse JSON from text, handling markdown code blocks."""
        import re
        text = text.strip()
        # Try to extract JSON from markdown code blocks
        match = re.search(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL)
        if match:
            text = match.group(1).strip()
        else:
            # Try to find JSON object/array boundaries
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1 and end > start:
                text = text[start:end + 1]
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {}
