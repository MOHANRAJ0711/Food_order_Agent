"""Shared Gemini client with timeout, retry/backoff and model fallback."""
from __future__ import annotations

import logging
import random
import time
from functools import lru_cache
from typing import Any

from google import genai
from google.genai import errors, types

from app.config import get_settings

log = logging.getLogger(__name__)
RETRYABLE_CODES = {408, 429, 500, 502, 503, 504}
FALLBACK_CODES = {404, 429, 500, 502, 503, 504}  # quota/overload is per model: try the next one


def _is_network_error(exc: Exception) -> bool:
    """Timeouts / connection failures from whichever HTTP library the SDK uses."""
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    names = " ".join(c.__name__ for c in type(exc).__mro__)
    return any(k in names for k in ("Timeout", "ConnectError", "TransportError", "NetworkError"))


class LLMUnavailableError(RuntimeError):
    """Gemini is not configured or kept failing after retries."""

    def __init__(self, message: str, retry_after: float | None = None, rate_limited: bool = False):
        super().__init__(message)
        self.retry_after = retry_after
        self.rate_limited = rate_limited


@lru_cache
def get_client() -> genai.Client:
    settings = get_settings()
    if not settings.gemini_api_key:
        raise LLMUnavailableError("GEMINI_API_KEY is not set. Add it to your .env file.")
    return genai.Client(
        api_key=settings.gemini_api_key,
        # Hard timeout so a stuck request can't hang the conversation; we do our own retries.
        # v1beta: the stable v1 endpoint rejects TTS `speechConfig` ("Unknown name speechConfig").
        http_options=types.HttpOptions(timeout=settings.gemini_timeout_seconds * 1000, api_version="v1beta"),
    )


def _call_one_model(client: Any, model: str, contents: Any, config: Any, retries: int) -> Any:
    attempt = 0
    while True:
        try:
            return client.models.generate_content(model=model, contents=contents, config=config)
        except errors.APIError as exc:
            code = getattr(exc, "code", None)
            if code not in RETRYABLE_CODES or attempt >= retries:
                raise
            delay = min(2 ** attempt + random.random(), 10)
            log.warning("Gemini %s on %s, retrying in %.1fs (attempt %d/%d)", code, model, delay, attempt + 1, retries)
        except Exception as exc:
            if not _is_network_error(exc):
                raise
            if attempt >= retries:
                raise LLMUnavailableError("Could not reach the AI service (timeout). Please try again.") from exc
            delay = 1.0
            log.warning("Gemini network error on %s (%s), retrying", model, type(exc).__name__)
        time.sleep(delay)
        attempt += 1


def generate_with_retry(client: Any, *, model: str, contents: Any, config: Any,
                        fallbacks: list[str] | None = None) -> Any:
    """generate_content with retries; falls back to other models if the primary
    is overloaded or unavailable."""
    settings = get_settings()
    candidates = [model] + [m for m in (settings.gemini_fallback_models if fallbacks is None else fallbacks) if m != model]
    last_exc: Exception | None = None
    for idx, name in enumerate(candidates):
        try:
            response = _call_one_model(client, name, contents, config,
                                       settings.gemini_max_retries if idx == 0 else 1)
            if idx:
                log.info("Answered by fallback model %s", name)
            return response
        except errors.APIError as exc:
            last_exc = exc
            code = getattr(exc, "code", None)
            log.error("Gemini call failed on %s (code=%s): %s", name, code, str(exc)[:300])
            if code not in FALLBACK_CODES:
                break
        except LLMUnavailableError as exc:
            last_exc = exc

    code = getattr(last_exc, "code", None)
    if isinstance(last_exc, LLMUnavailableError):
        raise last_exc
    if code == 429:
        raise LLMUnavailableError("The AI service is rate limited right now. Please try again in a moment.",
                                  retry_after=10, rate_limited=True) from last_exc
    if code == 402:
        raise LLMUnavailableError("The Gemini account has run out of credits. Top up billing in Google AI Studio "
                                  "(or use a different API key) and try again.") from last_exc
    if code in (400, 401, 403):
        raise LLMUnavailableError(f"AI service rejected the request ({code}). Check the API key.") from last_exc
    if code == 404:
        raise LLMUnavailableError("The configured Gemini model is not available. Set GEMINI_MODEL in .env.") from last_exc
    raise LLMUnavailableError("The AI service is busy right now. Please try again in a few seconds.") from last_exc
