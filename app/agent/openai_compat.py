"""Client for OpenAI-compatible chat + speech APIs: Groq (hosted open-source models such
as gpt-oss and Qwen, plus Whisper), a local Ollama server, or anything else that speaks
the same protocol. Errors become LLMUnavailableError so the rest of the app treats every
provider the same way."""
from __future__ import annotations

import logging
import random
import time
from functools import lru_cache

import httpx

from app.agent.gemini_client import LLMUnavailableError
from app.config import get_settings

log = logging.getLogger(__name__)

RETRYABLE = {408, 429, 500, 502, 503, 504}
TRY_NEXT_MODEL = RETRYABLE | {404, 400}  # 400 here = the model produced a broken tool call ("tool_use_failed")


@lru_cache
def _client() -> httpx.Client:
    s = get_settings()
    if not s.llm_api_key and "localhost" not in (s.llm_base_url or "") and "127.0.0.1" not in (s.llm_base_url or ""):
        raise LLMUnavailableError("No API key for the AI provider. Set GROQ_API_KEY (or LLM_API_KEY) in .env.")
    headers = {"Authorization": f"Bearer {s.llm_api_key}"} if s.llm_api_key else {}
    return httpx.Client(base_url=s.llm_base_url.rstrip("/"), headers=headers, timeout=s.gemini_timeout_seconds)


def _error_detail(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error", {})
        return f"{err.get('code') or err.get('type') or ''}: {err.get('message', '')}"[:300]
    except ValueError:
        return resp.text[:300]


def _post(path: str, model: str, retries: int, **kwargs) -> dict:
    attempt = 0
    while True:
        try:
            resp = _client().post(path, **kwargs)
        except httpx.TransportError as exc:
            if attempt >= retries:
                raise LLMUnavailableError("Could not reach the AI service (timeout). Please try again.") from exc
            log.warning("AI network error on %s (%s), retrying", model, type(exc).__name__)
            time.sleep(1.0)
            attempt += 1
            continue
        if resp.status_code < 400:
            return resp.json()
        detail = _error_detail(resp)
        if resp.status_code in RETRYABLE and attempt < retries:
            wait = float(resp.headers.get("retry-after") or 0) or min(2 ** attempt + random.random(), 8)
            log.warning("AI %s on %s, retrying in %.1fs: %s", resp.status_code, model, wait, detail)
            time.sleep(min(wait, 10))
            attempt += 1
            continue
        raise _ProviderError(resp.status_code, detail, resp.headers.get("retry-after"))


class _ProviderError(Exception):
    def __init__(self, code: int, detail: str, retry_after: str | None = None):
        super().__init__(f"{code} {detail}")
        self.code, self.detail, self.retry_after = code, detail, retry_after


def _friendly(exc: _ProviderError) -> LLMUnavailableError:
    if exc.code == 429:
        return LLMUnavailableError("The AI service is rate limited right now. Please try again in a moment.",
                                   retry_after=float(exc.retry_after or 10), rate_limited=True)
    if exc.code in (401, 403):
        return LLMUnavailableError("The AI provider rejected the API key. Check GROQ_API_KEY in .env.")
    if exc.code == 402:
        return LLMUnavailableError("The AI account has run out of credits.")
    if exc.code == 404:
        return LLMUnavailableError("The configured AI model is not available. Set LLM_MODEL in .env.")
    return LLMUnavailableError("The AI service is busy right now. Please try again in a few seconds.")


def chat_completion(messages: list[dict], tools: list[dict] | None = None, temperature: float = 0.4) -> dict:
    """One chat completion, trying LLM_MODEL then each LLM_FALLBACK_MODELS entry.
    Per-minute limits are per model, so a 429 moves straight to the next model; only when every model is
    limited do we wait (up to 10 s, as the provider asks) and go round once more."""
    s = get_settings()
    models = [s.llm_model] + [m for m in s.llm_fallback_models if m != s.llm_model]
    last: _ProviderError | None = None
    for round_no in range(2):
        all_limited = True
        for idx, model in enumerate(models):
            body = {"model": model, "messages": messages, "temperature": temperature, "max_completion_tokens": 700}
            if tools:
                body.update(tools=tools, tool_choice="auto")
            if s.llm_reasoning_effort and "gpt-oss" in model:
                body["reasoning_effort"] = s.llm_reasoning_effort
            try:
                data = _post("/chat/completions", model, 0, json=body)
                if idx or round_no:
                    log.info("Answered by %s (fallback/after wait)", model)
                return data
            except _ProviderError as exc:
                last = exc
                log.warning("AI call failed on %s (code=%s): %s", model, exc.code, exc.detail[:160])
                if exc.code != 429:
                    all_limited = False
                if exc.code not in TRY_NEXT_MODEL:
                    raise _friendly(exc) from exc
        if not all_limited or round_no or "per day" in (last.detail or ""):
            break  # a daily limit won't clear in seconds: answer now instead of making the caller wait
        wait = min(float(last.retry_after or 6), 10)
        log.info("All models rate limited; waiting %.1fs", wait)
        time.sleep(wait)
    raise _friendly(last) from last


def transcribe(audio: bytes, mime_type: str, prompt: str = "", language: str | None = None) -> str:
    """Speech-to-text with Whisper (OpenAI-compatible /audio/transcriptions)."""
    s = get_settings()
    data = {"model": s.stt_model, "response_format": "json", "temperature": "0"}
    if prompt:
        data["prompt"] = prompt
    if language:
        data["language"] = language
    try:
        result = _post("/audio/transcriptions", s.stt_model, 1,
                       data=data, files={"file": ("speech.wav", audio, mime_type or "audio/wav")})
    except _ProviderError as exc:
        log.error("Transcription failed (code=%s): %s", exc.code, exc.detail)
        raise _friendly(exc) from exc
    return (result.get("text") or "").strip()
