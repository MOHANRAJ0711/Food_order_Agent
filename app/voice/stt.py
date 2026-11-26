"""Speech-to-text using Gemini audio understanding."""
from __future__ import annotations

import re

from google.genai import types

from app.agent.gemini_client import generate_with_retry, get_client
from app.config import get_settings
from app.services.errors import ValidationError

SUPPORTED_MIME = {
    "audio/wav", "audio/x-wav", "audio/wave", "audio/mp3", "audio/mpeg", "audio/aiff",
    "audio/aac", "audio/ogg", "audio/flac", "audio/webm",
}
MAX_AUDIO_BYTES = 10 * 1024 * 1024  # ~ a few minutes of 16 kHz WAV

TRANSCRIBE_PROMPT = (
    "Transcribe this audio clip of a customer talking to a food-ordering assistant. "
    "Return ONLY the exact words spoken, in the language spoken, with no commentary, labels or quotes. "
    "Food names you may hear include Indian dishes such as biryani, paneer, naan, tikka, lassi, gulab jamun. "
    "If there is no intelligible speech, return an empty response."
)


def _menu_names() -> list[str]:
    """Dish names from the live menu. Listing the words we expect ("Chicken 65") is the cheapest way to
    stop a transcriber from hearing near-misses ("chicken 64", "in which country 65")."""
    try:
        from app.database import SessionLocal
        from app.services import menu_service
        with SessionLocal() as db:
            menu = menu_service.get_menu(db, include_unavailable=True)
        return [i["food_name"] for c in menu["categories"] for i in c["items"]]
    except Exception:  # transcription must still work if the menu can't be read
        return []


def build_transcribe_prompt(dishes: list[str]) -> str:
    if not dishes:
        return TRANSCRIBE_PROMPT
    return (
        "Transcribe this audio clip of a customer ordering food on a phone call to an Indian restaurant. "
        "The customer likely speaks Indian English, possibly mixed with Hindi, Tamil or other Indian languages. "
        "Return ONLY the exact words spoken, with no commentary, labels or quotes.\n"
        f"The menu has these dishes; when a word sounds like one of them, spell it exactly like this: {', '.join(dishes)}.\n"
        "Common phrases: add, remove, cancel, make it, one more, my bill, place the order, delivery, address.\n"
        "If there is no intelligible speech, return an empty response."
    )


def transcribe(audio: bytes, mime_type: str = "audio/wav", client=None) -> str:
    mime_type = (mime_type or "audio/wav").split(";")[0].strip().lower()
    if mime_type not in SUPPORTED_MIME:
        raise ValidationError(f"Unsupported audio type {mime_type}.", code="unsupported_audio")
    if not audio or len(audio) < 1000:
        raise ValidationError("Audio clip is empty or too short.", code="audio_too_short")
    if len(audio) > MAX_AUDIO_BYTES:
        raise ValidationError("Audio clip is too long.", code="audio_too_long")

    settings = get_settings()
    response = generate_with_retry(
        client or get_client(),
        model=settings.gemini_stt_model,
        contents=[build_transcribe_prompt(_menu_names()), types.Part.from_bytes(data=audio, mime_type=mime_type)],
        config=types.GenerateContentConfig(temperature=0),
    )
    text = (response.text or "").strip().strip('"').strip()
    return _drop_non_speech(text)


# What transcription models tend to return for noise or silence instead of an empty answer.
_NOISE_ONLY = re.compile(r"^(?:\s|[.,!?…-]|\[[^\]]*\]|\([^)]*\)|\b(?:um+|uh+|hmm+|mm+|ah+|oh)\b)*$", re.IGNORECASE)


def _drop_non_speech(text: str) -> str:
    """Treat '[background noise]', '(silence)', '...', 'hmm' and the like as no speech at all, so the
    agent doesn't answer sounds nobody said."""
    return "" if _NOISE_ONLY.match(text) else text
