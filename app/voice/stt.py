"""Speech-to-text using Gemini audio understanding."""
from __future__ import annotations

import array
import io
import re
import sys
import wave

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


def _area_names() -> list[str]:
    """Delivery areas we serve, so "Velachery" isn't heard as "Villa Cherry"."""
    try:
        from sqlalchemy import select

        from app.database import SessionLocal
        from app.models import Locality
        with SessionLocal() as db:
            return list(db.scalars(select(Locality.name)))
    except Exception:
        return []


LANGUAGE_HINTS = {
    "ta": "The customer chose Tamil: write Tamil speech in Tamil script; keep English words and dish names in English. ",
    "hi": "The customer chose Hindi: write Hindi speech in Devanagari; keep English words and dish names in English. ",
}


def build_transcribe_prompt(dishes: list[str], areas: list[str] | None = None, language: str | None = None) -> str:
    if not dishes:
        return TRANSCRIBE_PROMPT
    return (
        "Transcribe this audio clip of a customer ordering food on a phone call to an Indian restaurant. "
        "The customer likely speaks Indian English, possibly mixed with Hindi, Tamil or other Indian languages. "
        + LANGUAGE_HINTS.get((language or "").split("-")[0].lower(), "")
        + "Return ONLY the exact words spoken, every word from the first to the last, with no commentary, labels or "
        "quotes. Never shorten a sentence to just the dish name.\n"
        f"The menu has these dishes; when a word sounds like one of them, spell it exactly like this: {', '.join(dishes)}.\n"
        + (f"Delivery areas; spell them like this when you hear them: {', '.join(areas)}.\n" if areas else "")
        + "Common phrases: add, remove, cancel, make it, one more, my bill, place the order, delivery, address.\n"
        "If there is no intelligible speech (silence, noise, breathing), return an empty response. Never guess: "
        "the dish list only fixes spelling of words actually spoken, it is not something to fill silence with."
    )


def transcribe(audio: bytes, mime_type: str = "audio/wav", client=None, language: str | None = None) -> str:
    mime_type = (mime_type or "audio/wav").split(";")[0].strip().lower()
    if mime_type not in SUPPORTED_MIME:
        raise ValidationError(f"Unsupported audio type {mime_type}.", code="unsupported_audio")
    if not audio or len(audio) < 1000:
        raise ValidationError("Audio clip is empty or too short.", code="audio_too_short")
    if len(audio) > MAX_AUDIO_BYTES:
        raise ValidationError("Audio clip is too long.", code="audio_too_long")

    if _is_silent_wav(audio):
        # Never send silence to the model: with the menu in the prompt it "hears" a dish name in it
        # (2 s of silence came back as "Paneer Tikka" and was added to the cart).
        return ""
    settings = get_settings()
    if settings.stt_provider == "whisper" and client is None:
        return _transcribe_whisper(audio, mime_type, language)
    response = generate_with_retry(
        client or get_client(),
        model=settings.gemini_stt_model,
        contents=[build_transcribe_prompt(_menu_names(), _area_names(), language), types.Part.from_bytes(data=audio, mime_type=mime_type)],
        config=types.GenerateContentConfig(temperature=0),
    )
    text = (response.text or "").strip().strip('"').strip()
    return _drop_non_speech(text)


WHISPER_LANGUAGES = {"ta": "ta", "hi": "hi"}  # English stays auto-detect so Tanglish/Hinglish still works
# Whisper's classic inventions on noise/near-silence (learnt from video subtitles).
_WHISPER_PHANTOMS = re.compile(
    r"^\s*(thank you( very much)?|thanks for watching|please subscribe|subtitles by.*|you|bye|"
    r"நன்றி|धन्यवाद)[.!\s]*$", re.IGNORECASE)


def _transcribe_whisper(audio: bytes, mime_type: str, language: str | None) -> str:
    from app.agent import openai_compat

    # Whisper's prompt is a short spelling hint (about 200 tokens), not instructions.
    hint = ", ".join(_menu_names() + _area_names())[:700]
    code = WHISPER_LANGUAGES.get((language or "").split("-")[0].lower())
    text = openai_compat.transcribe(audio, mime_type, prompt=hint, language=code)
    text = text.strip().strip('"').strip()
    if _WHISPER_PHANTOMS.match(text):
        return ""
    if hint and text.replace(" ", "") == hint[: len(text)].replace(" ", ""):
        return ""  # echoed the spelling hint back instead of transcribing
    return _drop_non_speech(text)


SILENCE_RMS = 120  # 16-bit PCM; quiet room noise is ~20-80, speech is in the thousands


def _is_silent_wav(audio: bytes) -> bool:
    """True if a PCM WAV clip has no real sound in it (the browser sends 16-bit mono WAV).
    Anything we can't parse is passed on to the model unchanged."""
    if audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
        return False
    try:
        with wave.open(io.BytesIO(audio)) as w:
            if w.getsampwidth() != 2:
                return False
            frames = w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        return False
    samples = array.array("h", frames[: len(frames) - len(frames) % 2])
    if not samples:
        return True
    if sys.byteorder == "big":
        samples.byteswap()
    # Loudest 50 ms window: a short word in a long silent clip must still count as speech.
    window = 800
    loudest = max(
        (sum(s * s for s in samples[i:i + window]) / len(samples[i:i + window])) ** 0.5
        for i in range(0, len(samples), window)
    )
    return loudest < SILENCE_RMS


# What transcription models tend to return for noise or silence instead of an empty answer.
_NOISE_ONLY = re.compile(r"^(?:\s|[.,!?…-]|\[[^\]]*\]|\([^)]*\)|\b(?:um+|uh+|hmm+|mm+|ah+|oh)\b)*$", re.IGNORECASE)


def _drop_non_speech(text: str) -> str:
    """Treat '[background noise]', '(silence)', '...', 'hmm' and the like as no speech at all, so the
    agent doesn't answer sounds nobody said."""
    return "" if _NOISE_ONLY.match(text) else text
