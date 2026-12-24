"""Voice Block - gTTS (TTS) + SpeechRecognition/Google (STT)"""

import asyncio
import base64
import os
import tempfile
import wave
from typing import Any, Dict

from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind
from app.core.one_call import one_call
from app.core.product_says import in_folder, product_source

_SUPPORTED_LANGS = {
    "en": "English", "es": "Spanish", "ar": "Arabic", "fr": "French",
    "de": "German", "zh": "Chinese", "ja": "Japanese", "hi": "Hindi",
    "pt": "Portuguese", "ru": "Russian", "tr": "Turkish", "ko": "Korean",
    "it": "Italian", "nl": "Dutch", "pl": "Polish",
}


def _tts_sync(text: str, lang: str) -> tuple[bytes, str]:
    from gtts import gTTS
    tts = gTTS(text=text, lang=lang, slow=False)
    with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
        tts.save(f.name)
        tmp = f.name
    try:
        with open(tmp, "rb") as f:
            data = f.read()
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return data, "mp3"


def _missing_sound(file_path: str) -> str:
    """What a cut WAV file lacks, by its own heading; empty when it is whole or keeps no such heading."""
    try:
        with wave.open(file_path, "rb") as sound:
            said, rate = sound.getnframes(), sound.getframerate()
            there = len(sound.readframes(said)) // (sound.getsampwidth() * sound.getnchannels())
    except (wave.Error, EOFError):
        return ""
    return f"the file is cut: {there / rate:.1f} of {said / rate:.1f} seconds are there" if there < said else ""


def _stt_sync(file_path: str, lang: str = None) -> str:
    import speech_recognition as sr
    r = sr.Recognizer()
    with sr.AudioFile(file_path) as source:
        r.adjust_for_ambient_noise(source, duration=0.5)
        audio = r.record(source)
    # Uses Google's free STT API — no key required
    return r.recognize_google(audio, language=lang) if lang else r.recognize_google(audio)


class VoiceBlock(UniversalBlock):
    """TTS via gTTS (free, no key) · STT via Google SpeechRecognition (free, no key)"""

    name = "voice"
    version = "2.0"
    description = "Text-to-speech (gTTS) and speech-to-text (Google STT) — no API key needed"
    layer = 3
    tags = ["domain", "audio", "tts", "stt"]
    requires = []

    ui_schema = {
        "input": {
            "type": "audio",
            "accept": [".mp3", ".wav", ".webm", ".m4a"],
            "placeholder": "Record or upload audio...",
            "multiline": False,
        },
        "output": {
            "type": "text",
            "fields": [{"name": "text", "type": "text", "label": "Transcription"}],
        },
        "quick_actions": [
            {"icon": "🔊", "label": "Text to Speech", "prompt": "Convert this to speech"},
            {"icon": "🎤", "label": "Transcribe", "prompt": "Transcribe audio"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        names = (("operation", "action"), ("text", "input"), ("lang", "language"), ("file_path", "path"))
        operation = one_call(input_data if isinstance(input_data, dict) else {}, params, same=names).get("operation", "tts")
        # A bare string is what is to be spoken, or for a transcript the file to read.
        bare = "text" if operation == "tts" else "file_path"
        inside = input_data if isinstance(input_data, dict) else {bare: input_data} if isinstance(input_data, str) and input_data else {}
        said = one_call(inside, params, same=names)
        text, lang = said.get("text") or "", said.get("lang")
        if lang is not None and lang not in _SUPPORTED_LANGS:
            return {"status": "error", "error": f"language {str(lang)[:20]!r} is not supported; there are {', '.join(sorted(_SUPPORTED_LANGS))}"}

        # ── TTS ──────────────────────────────────────────────────────────────
        if operation == "tts":
            if not isinstance(text, str) or not text.strip():
                return {"status": "error", "error": "Text required for TTS"}
            lang = lang or "en"

            if params.get("provider") == "mock":
                # Deterministic offline TTS — no gTTS network call.
                return {
                    "status": "success",
                    "operation": "tts",
                    "provider": "mock",
                    "format": "mp3",
                    "audio_base64": "",
                    "note": "deterministic mock TTS - no network",
                }

            try:
                loop = asyncio.get_event_loop()
                audio_bytes, fmt = await loop.run_in_executor(None, _tts_sync, text, lang)
                b64 = base64.b64encode(audio_bytes).decode()
                return {
                    "status": "success",
                    "operation": "tts",
                    "audio_base64": b64,
                    "format": fmt,
                    "lang": lang,
                    "lang_name": _SUPPORTED_LANGS[lang],
                    "chars": len(text),
                    "size_bytes": len(audio_bytes),
                    "note": "Decode audio_base64 and play as MP3",
                }
            except Exception as e:
                return {"status": "error", "error": str(e), "error_kind": error_kind(e), "operation": "tts"}

        # ── STT ──────────────────────────────────────────────────────────────
        elif operation in ("stt", "transcribe"):
            if not said.get("file_path"):
                return {"status": "error", "error": "file_path required for STT (WAV/AIFF/FLAC supported)"}
            mine = product_source(inside, params, ("file_path", "path"))
            file_path = next(iter(mine.values())) if mine else in_folder(said["file_path"], params, self.config)
            if not os.path.exists(file_path):
                return {"status": "error", "error": f"Audio file not found: {file_path}"}
            missing = _missing_sound(file_path)
            if missing:
                return {"status": "error", "operation": "stt", "error": missing}
            try:
                loop = asyncio.get_event_loop()
                transcript = await loop.run_in_executor(None, _stt_sync, file_path, lang)
                return {
                    "status": "success",
                    "operation": "stt",
                    "text": transcript,
                    "lang": lang or "en (none was said)",
                    "file": os.path.basename(file_path),
                }
            except Exception as e:
                return {"status": "error", "error": str(e), "error_kind": error_kind(e), "operation": "stt"}

        # ── Languages list ────────────────────────────────────────────────────
        elif operation == "languages":
            return {"status": "success", "languages": _SUPPORTED_LANGS}

        return {"status": "error", "error": f"Unknown operation: {operation}. Use: tts, stt, languages"}
