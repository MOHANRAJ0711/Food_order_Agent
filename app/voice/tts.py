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


def synthesize(text: str, voice: str | None = None, client=None) -> bytes:
    text = re.sub(r"[*_#`>]", "", (text or "")).strip()
    if not text:
        raise ValidationError("Nothing to speak.", code="empty_text")
    text = text[:MAX_TTS_CHARS]

    settings = get_settings()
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
