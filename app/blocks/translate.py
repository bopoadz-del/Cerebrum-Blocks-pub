"""Translate Block - deep-translator (Google Translate, no API key)"""

import asyncio
from typing import Any, Dict

from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind

_LANG_CODES = {
    "english": "en", "spanish": "es", "arabic": "ar", "french": "fr",
    "german": "de", "chinese": "zh-CN", "japanese": "ja", "hindi": "hi",
    "portuguese": "pt", "russian": "ru", "turkish": "tr", "korean": "ko",
    "italian": "it", "dutch": "nl", "polish": "pl", "thai": "th",
    "vietnamese": "vi", "indonesian": "id", "malay": "ms", "ukrainian": "uk",
}


def _normalize_lang(lang: str) -> str:
    if not lang:
        return "en"
    l = lang.lower().strip()
    return _LANG_CODES.get(l, l)


def _translate_sync(text: str, source: str, target: str) -> tuple[str, str]:
    from deep_translator import GoogleTranslator, single_detection
    detected = source
    if source == "auto":
        try:
            detected = single_detection(text[:200], api_key=None)
        except Exception:
            detected = "unknown"
    translator = GoogleTranslator(source=source, target=target)
    out = []
    for piece, gap in _pieces(text):
        done = translator.translate(piece)
        if not done:
            raise RuntimeError(f"the service gave nothing back for a part of {len(piece)} characters; nothing is given as if it were whole")
        out.append(done + gap)
    return "".join(out), detected


def _pieces(text: str, most: int = 5000) -> list[tuple[str, str]]:
    """The whole text in parts the service takes, each with the white space that follows it."""
    pieces = []
    while len(text) > most:
        cut = max(text.rfind("\n", 1, most), text.rfind(". ", 1, most) + 1)
        if cut < most // 2:
            cut = text.rfind(" ", 1, most)
        if cut < 1:
            cut = most
        rest = text[cut:].lstrip()
        pieces.append((text[:cut], text[cut:len(text) - len(rest)]))
        text = rest
    return pieces + ([(text, "")] if text else [])


class TranslateBlock(UniversalBlock):
    """Multi-language translation via Google Translate (deep-translator, no API key)"""

    name = "translate"
    version = "2.0"
    description = (
        "Translates a whole text through the public Google Translate service, without a key: the text leaves the server. A long text is sent in parts of "
        "5,000 characters and comes back joined; if one part fails the call fails. The target said beside the input is the product's; none said is Spanish."
    )
    layer = 3
    tags = ["domain", "nlp", "translation"]
    requires = []

    # Canonical text key for chain unwrapping — overrides the orchestrator's
    # global priority list. Without this, a translate -> chat chain leans on
    # the fact that "translated" happens to be in _TEXT_OUTPUT_FIELDS; with
    # this, the contract is explicit and survives any list reordering.
    # See CONTRIBUTING.md "Block output contracts".
    text_output_field = "translated"

    ui_schema = {
        "input": {
            "type": "text",
            "accept": None,
            "placeholder": "Enter text to translate...",
            "multiline": True,
        },
        "output": {
            "type": "text",
            "fields": [
                {"name": "translated", "type": "text", "label": "Translation"},
                {"name": "source_language", "type": "text", "label": "From"},
                {"name": "target_language", "type": "text", "label": "To"},
            ],
        },
        "quick_actions": [
            {"icon": "🇪🇸", "label": "To Spanish", "prompt": "Translate to Spanish: "},
            {"icon": "🇸🇦", "label": "To Arabic", "prompt": "Translate to Arabic: "},
            {"icon": "🇫🇷", "label": "To French", "prompt": "Translate to French: "},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if isinstance(input_data, str):
            input_data = {"text": input_data}
        said = one_call(input_data, params, same=(("target", "target_language"), ("source", "source_language")))

        if said.get("operation") == "languages":
            return {"status": "success", "languages": _LANG_CODES}

        text = said.get("text") or said.get("input") or ""
        if not isinstance(text, str) or not text.strip():
            return {"status": "error", "error": "Text is required"}
        text = text.strip()

        target = _normalize_lang(said.get("target") or "es")
        source = _normalize_lang(said.get("source") or "auto")

        # Tests and offline callers request provider="mock": deterministic,
        # no network. Previously ignored — the block always called Google
        # Translate, which hangs on CI.
        if params.get("provider") == "mock":
            return {
                "status": "success",
                "original": text,
                "translated": text,
                "source_language": source,
                "target_language": target,
                "char_count": len(text),
                "provider": "mock",
            }

        try:
            loop = asyncio.get_event_loop()
            translated, detected = await loop.run_in_executor(
                None, _translate_sync, text, source, target
            )
            return {
                "status": "success",
                "original": text,
                "translated": translated,
                "source_language": detected if source == "auto" else source,
                "target_language": target,
                "char_count": len(text),
            }
        except Exception as e:
            return {"status": "error", "error": str(e), "error_kind": error_kind(e), "target": target}
