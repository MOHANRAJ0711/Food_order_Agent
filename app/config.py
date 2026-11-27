"""Application settings loaded from environment variables (.env supported)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal
from functools import lru_cache

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return value if value not in (None, "") else default


def _bool(name: str, default: bool) -> bool:
    raw = _env(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


PROVIDER_DEFAULTS = {  # base URL, chat model, fallback models
    # each Groq model has its own free daily allowance: more backups = more replies per day
    "groq": ("https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "openai/gpt-oss-20b,qwen/qwen3.8-27b"),
    "ollama": ("http://localhost:11434/v1", "qwen2.5:7b", ""),
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini", ""),
}


def _llm_provider() -> str:
    """gemini | groq | ollama | openai. Default: groq when a Groq key is configured, else gemini."""
    explicit = (_env("LLM_PROVIDER") or "").strip().lower()
    if explicit:
        return explicit
    return "groq" if _env("GROQ_API_KEY") else "gemini"


def _provider_default(index: int) -> str:
    return PROVIDER_DEFAULTS.get(_llm_provider(), PROVIDER_DEFAULTS["groq"])[index]


@dataclass(frozen=True)
class Settings:
    # --- Which AI runs the conversation -----------------------------------
    # gemini: Google Gemini (google-genai SDK). groq / ollama / openai: any OpenAI-compatible API, e.g. open-source
    # gpt-oss / Qwen / Llama models hosted by Groq, or running locally in Ollama.
    llm_provider: str = field(default_factory=_llm_provider)
    llm_base_url: str = field(default_factory=lambda: _env("LLM_BASE_URL") or _provider_default(0))
    llm_api_key: str | None = field(default_factory=lambda: _env("LLM_API_KEY") or _env("GROQ_API_KEY"))
    llm_model: str = field(default_factory=lambda: _env("LLM_MODEL") or _provider_default(1))
    llm_fallback_models: list[str] = field(default_factory=lambda: [
        m.strip() for m in (_env("LLM_FALLBACK_MODELS") or _provider_default(2)).split(",") if m.strip()])
    # lite: compact rules + 15 tools (~2k tokens per request) for small per-minute token budgets such as Groq's
    # free tier; full: the complete prompt (~5.5k tokens). Default: lite for Groq/Ollama, full otherwise.
    prompt_profile: str = field(default_factory=lambda: (_env("PROMPT_PROFILE") or
                                                         ("lite" if _llm_provider() in ("groq", "ollama") else "full")).lower())
    # gpt-oss models think before answering; "low" keeps phone replies fast.
    llm_reasoning_effort: str | None = field(default_factory=lambda: _env("LLM_REASONING_EFFORT", "low"))
    # Speech-to-text: whisper (OpenAI-compatible /audio/transcriptions, e.g. Groq) or gemini.
    stt_provider: str = field(default_factory=lambda: (_env("STT_PROVIDER") or
                                                       ("gemini" if _llm_provider() == "gemini" else "whisper")).lower())
    stt_model: str = field(default_factory=lambda: _env("STT_MODEL", "whisper-large-v3"))
    # Assistant voice from the server: gemini, or browser (the page speaks with the browser's own voices).
    # gemini | edge (free Microsoft neural voices, Tamil/English/Hindi female) | browser (the page's own voices)
    tts_provider: str = field(default_factory=lambda: (_env("TTS_PROVIDER") or
                                                       ("gemini" if _llm_provider() == "gemini" else "edge")).lower())

    # --- Infrastructure -------------------------------------------------
    database_url: str = field(
        default_factory=lambda: _env(
            "DATABASE_URL",
            "postgresql+psycopg://foodagent:foodagent@localhost:5433/foodagent",
        )
    )
    seed_on_startup: bool = field(default_factory=lambda: _bool("SEED_ON_STARTUP", True))
    # salem: one hotel in Salem with the Salem city/district address data (app/data/salem.py).
    # demo_multi_city: the earlier 3-kitchen sample data (Chennai, Coimbatore, Salem), kept for tests/demos.
    seed_profile: str = field(default_factory=lambda: (_env("SEED_PROFILE", "salem") or "salem").lower())
    # district: anywhere in Salem district is deliverable (distance only sets the travel time);
    # radius: only within DELIVERY_RADIUS_KM of a kitchen. Default: district for the Salem hotel.
    delivery_area_rule: str = field(default_factory=lambda: (_env("DELIVERY_AREA_RULE") or (
        "district" if (_env("SEED_PROFILE", "salem") or "salem").lower() == "salem" else "radius")).lower())
    cors_origins: list[str] = field(
        default_factory=lambda: [o.strip() for o in (_env("CORS_ORIGINS", "*") or "*").split(",")]
    )

    # --- Gemini -----------------------------------------------------------
    gemini_api_key: str | None = field(default_factory=lambda: _env("GEMINI_API_KEY") or _env("GOOGLE_API_KEY"))
    gemini_model: str = field(default_factory=lambda: _env("GEMINI_MODEL", "gemini-3.5-flash"))
    gemini_stt_model: str = field(default_factory=lambda: _env("GEMINI_STT_MODEL") or _env("GEMINI_MODEL", "gemini-3.5-flash"))
    gemini_tts_model: str = field(default_factory=lambda: _env("GEMINI_TTS_MODEL", "gemini-2.5-flash-preview-tts"))
    gemini_tts_voice: str = field(default_factory=lambda: _env("GEMINI_TTS_VOICE", "Kore"))
    gemini_temperature: float = field(default_factory=lambda: float(_env("GEMINI_TEMPERATURE", "0.7")))
    # Reasoning effort for models that "think" before answering: minimal | low | medium | high (unset = model default).
    gemini_thinking_level: str | None = field(default_factory=lambda: _env("GEMINI_THINKING_LEVEL"))
    gemini_max_retries: int = field(default_factory=lambda: int(_env("GEMINI_MAX_RETRIES", "1")))
    gemini_timeout_seconds: int = field(default_factory=lambda: int(_env("GEMINI_TIMEOUT_SECONDS", "30")))
    # Tried in order when the primary model is overloaded / unavailable.
    gemini_fallback_models: list[str] = field(
        default_factory=lambda: [m.strip() for m in (_env("GEMINI_FALLBACK_MODELS", "gemini-3.6-flash,gemini-3.5-flash-lite") or "").split(",") if m.strip()]
    )
    agent_max_tool_rounds: int = field(default_factory=lambda: int(_env("AGENT_MAX_TOOL_ROUNDS", "8")))
    agent_history_limit: int = field(default_factory=lambda: int(_env("AGENT_HISTORY_LIMIT", "40")))
    # Conversation history sent to OpenAI-compatible models: newest turns in full, older ones collapsed, oldest
    # summarised, within this many (estimated) tokens. Lower = cheaper; the live STATE always carries the facts.
    history_token_budget: int = field(default_factory=lambda: int(_env("HISTORY_TOKEN_BUDGET", "0")) or 0)
    history_full_turns: int = field(default_factory=lambda: int(_env("HISTORY_FULL_TURNS", "2")))

    # --- Business rules (never decided by the LLM) -----------------------
    restaurant_name: str = field(default_factory=lambda: _env("RESTAURANT_NAME", "Spice Route Kitchen"))
    assistant_name: str = field(default_factory=lambda: _env("ASSISTANT_NAME", "Priya"))
    currency_symbol: str = field(default_factory=lambda: _env("CURRENCY_SYMBOL", "₹"))
    tax_rate: Decimal = field(default_factory=lambda: Decimal(_env("TAX_RATE", "0.05")))
    delivery_charge: Decimal = field(default_factory=lambda: Decimal(_env("DELIVERY_CHARGE", "40")))
    free_delivery_threshold: Decimal = field(default_factory=lambda: Decimal(_env("FREE_DELIVERY_THRESHOLD", "499")))
    # Sanity cap only: real limits come from kitchen capacity (see kitchen_service).
    max_quantity_per_item: int = field(default_factory=lambda: int(_env("MAX_QUANTITY_PER_ITEM", "3000")))
    max_distinct_items: int = field(default_factory=lambda: int(_env("MAX_DISTINCT_ITEMS", "25")))
    # Above this many of one dish the agent must read the quantity back and get a "yes" first
    # (speech recognition turns "two" into "200" more often than people order 200).
    large_quantity_confirm: int = field(default_factory=lambda: int(_env("LARGE_QUANTITY_CONFIRM", "20")))
    # Human support for complaints / angry callers. Leave empty if there's no number to give out.
    support_phone: str | None = field(default_factory=lambda: _env("SUPPORT_PHONE"))
    support_callback_minutes: int = field(default_factory=lambda: int(_env("SUPPORT_CALLBACK_MINUTES", "15")))

    # --- Branches, delivery area & kitchen scheduling ----------------------
    shop_timezone: str = field(default_factory=lambda: _env("SHOP_TIMEZONE", "Asia/Kolkata"))
    branch_open: str = field(default_factory=lambda: _env("BRANCH_OPEN", "10:00"))
    branch_close: str = field(default_factory=lambda: _env("BRANCH_CLOSE", "23:00"))
    delivery_radius_km: float = field(default_factory=lambda: float(_env("DELIVERY_RADIUS_KM", "50")))
    avg_delivery_speed_kmph: float = field(default_factory=lambda: float(_env("AVG_DELIVERY_SPEED_KMPH", "25")))
    road_factor: float = field(default_factory=lambda: float(_env("ROAD_FACTOR", "1.3")))
    min_travel_minutes: int = field(default_factory=lambda: int(_env("MIN_TRAVEL_MINUTES", "10")))
    packing_minutes: int = field(default_factory=lambda: int(_env("PACKING_MINUTES", "5")))
    # Time for the kitchen to accept a new ticket before cooking starts. It is also the
    # customer's window to cancel an ASAP order (cancelling is allowed until cooking starts).
    order_accept_minutes: int = field(default_factory=lambda: int(_env("ORDER_ACCEPT_MINUTES", "2")))
    schedule_recheck_tolerance_min: int = field(default_factory=lambda: int(_env("SCHEDULE_RECHECK_TOLERANCE_MIN", "10")))
    bulk_cancel_cutoff_hours: int = field(default_factory=lambda: int(_env("BULK_CANCEL_CUTOFF_HOURS", "24")))
    max_advance_days: int = field(default_factory=lambda: int(_env("MAX_ADVANCE_DAYS", "60")))
    allow_prebook_when_closed: bool = field(default_factory=lambda: _bool("ALLOW_PREBOOK_WHEN_CLOSED", False))
    # Advance order status automatically with elapsed time (demo realism).
    simulate_order_progress: bool = field(default_factory=lambda: _bool("SIMULATE_ORDER_PROGRESS", True))
    # Admin endpoints (status updates, menu availability) require this key.
    admin_api_key: str | None = field(default_factory=lambda: _env("ADMIN_API_KEY"))


@lru_cache
def get_settings() -> Settings:
    return Settings()
