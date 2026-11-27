"""Text-to-speech using a Gemini TTS model. Returns WAV bytes."""
from __future__ import annotations

import io
import re
import wave

from google.genai import types

from app.agent.gemini_client import LLMUnavailableError, generate_with_retry, get_client
from app.config import get_settings
from app.services.errors import ValidationError

MAX_TTS_CHARS = 1500


def _pcm_to_wav(pcm: bytes, rate: int = 24000, channels: int = 1, sample_width: int = 2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(sample_width)
        wav.setframerate(rate)
        wav.writeframes(pcm)
    return buf.getvalue()


def _rate_from_mime(mime: str | None) -> int:
    match = re.search(r"rate=(\d+)", mime or "")
    return int(match.group(1)) if match else 24000


# Natural neural voices (female), picked by the script of the text being spoken.
EDGE_VOICES = {"ta": "ta-IN-PallaviNeural", "hi": "hi-IN-SwaraNeural", "en": "en-IN-NeerjaExpressiveNeural"}
_EDGE_CACHE: dict[str, bytes] = {}  # fillers and greetings repeat: serve them instantly


def edge_voice_for(text: str) -> str:
    if re.search(r"[\u0B80-\u0BFF]", text):
        return EDGE_VOICES["ta"]
    if re.search(r"[\u0900-\u097F]", text):
        return EDGE_VOICES["hi"]
    return EDGE_VOICES["en"]


def _edge_tts(text: str) -> bytes:
    """MP3 from Microsoft's neural voices (the Edge "Read Aloud" service, used through edge-tts: free, no key,
    unofficial - it can change or stop working, so keep the browser voice as the fallback)."""
    import asyncio

    import edge_tts

    voice = edge_voice_for(text)
    key = f"{voice}|{text}"
    if key in _EDGE_CACHE:
        return _EDGE_CACHE[key]

    async def run() -> bytes:
        audio = bytearray()
        async for chunk in edge_tts.Communicate(text, voice, rate="+4%").stream():
            if chunk["type"] == "audio":
                audio.extend(chunk["data"])
        return bytes(audio)

    try:
        data = asyncio.run(run())
    except Exception as exc:  # network / service change: the page falls back to the browser voice
        raise LLMUnavailableError(f"Neural voice unavailable ({type(exc).__name__}).") from exc
    if not data:
        raise LLMUnavailableError("Neural voice returned no audio.")
    if len(text) <= 120:
        if len(_EDGE_CACHE) > 300:
            _EDGE_CACHE.clear()
        _EDGE_CACHE[key] = data
    return data


def audio_mime(data: bytes) -> str:
    return "audio/wav" if data[:4] == b"RIFF" else "audio/mpeg"


def synthesize(text: str, voice: str | None = None, client=None) -> bytes:
    text = re.sub(r"[*_#`>]", "", (text or "")).strip()
    if not text:
        raise ValidationError("Nothing to speak.", code="empty_text")
    text = text[:MAX_TTS_CHARS]

    settings = get_settings()
    if settings.tts_provider == "edge" and client is None:
        return _edge_tts(text)
    if settings.tts_provider != "gemini" and client is None:
        raise LLMUnavailableError("Server voice is off (TTS_PROVIDER=browser); the page speaks with the browser voice.")
    response = generate_with_retry(
        client or get_client(),
        model=settings.gemini_tts_model,
        fallbacks=[],
        contents=f"Say in a warm, friendly, clear tone: {text}",
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice or settings.gemini_tts_voice)
                )
            ),
        ),
    )
    try:
        part = response.candidates[0].content.parts[0]
        data, mime = part.inline_data.data, part.inline_data.mime_type
    except (AttributeError, IndexError, TypeError) as exc:
        raise LLMUnavailableError("TTS returned no audio.") from exc
    if mime and "wav" in mime:
        return data
    return _pcm_to_wav(data, rate=_rate_from_mime(mime))
