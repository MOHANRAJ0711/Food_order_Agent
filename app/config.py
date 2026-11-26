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


@dataclass(frozen=True)
class Settings:
    # --- Infrastructure -------------------------------------------------
    database_url: str = field(
        default_factory=lambda: _env(
            "DATABASE_URL",
            "postgresql+psycopg://foodagent:foodagent@localhost:5433/foodagent",
        )
    )
    seed_on_startup: bool = field(default_factory=lambda: _bool("SEED_ON_STARTUP", True))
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

    # --- Business rules (never decided by the LLM) -----------------------
    restaurant_name: str = field(default_factory=lambda: _env("RESTAURANT_NAME", "Spice Route Kitchen"))
    assistant_name: str = field(default_factory=lambda: _env("ASSISTANT_NAME", "Priya"))
    currency_symbol: str = field(default_factory=lambda: _env("CURRENCY_SYMBOL", "₹"))
    tax_rate: Decimal = field(default_factory=lambda: Decimal(_env("TAX_RATE", "0.05")))
    delivery_charge: Decimal = field(default_factory=lambda: Decimal(_env("DELIVERY_CHARGE", "40")))
    free_delivery_threshold: Decimal = field(default_factory=lambda: Decimal(_env("FREE_DELIVERY_THRESHOLD", "499")))
    max_quantity_per_item: int = field(default_factory=lambda: int(_env("MAX_QUANTITY_PER_ITEM", "20")))
    max_distinct_items: int = field(default_factory=lambda: int(_env("MAX_DISTINCT_ITEMS", "25")))
    delivery_buffer_minutes: int = field(default_factory=lambda: int(_env("DELIVERY_BUFFER_MINUTES", "30")))
    # Advance order status automatically with elapsed time (demo realism).
    simulate_order_progress: bool = field(default_factory=lambda: _bool("SIMULATE_ORDER_PROGRESS", True))
    # Admin endpoints (status updates, menu availability) require this key.
    admin_api_key: str | None = field(default_factory=lambda: _env("ADMIN_API_KEY"))


@lru_cache
def get_settings() -> Settings:
    return Settings()
