"""FastAPI entry point: `uvicorn app.main:app --reload`."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import DBAPIError

from app.agent.gemini_client import LLMUnavailableError
from app.api import admin, chat, menu, sessions
from app.config import get_settings
from app.database import SessionLocal, init_db
from app.seed import seed_menu
from app.services.errors import ServiceError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    if get_settings().seed_on_startup:
        with SessionLocal() as db:
            inserted = seed_menu(db)
            if inserted:
                log.info("Seeded %d menu items", inserted)
    if not get_settings().gemini_api_key:
        log.warning("GEMINI_API_KEY not set - REST APIs work, but chat/voice endpoints will return 503.")
    yield


settings = get_settings()
app = FastAPI(title=f"{settings.restaurant_name} - Food Order Voice Agent", version="1.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(ServiceError)
async def service_error_handler(_: Request, exc: ServiceError):
    return JSONResponse(status_code=exc.status_code, content=exc.to_dict())


@app.exception_handler(LLMUnavailableError)
async def llm_error_handler(_: Request, exc: LLMUnavailableError):
    headers = {"Retry-After": str(int(exc.retry_after))} if exc.retry_after else None
    return JSONResponse(
        status_code=429 if exc.rate_limited else 503,
        content={"ok": False, "error": "llm_unavailable", "message": str(exc)},
        headers=headers,
    )


@app.exception_handler(DBAPIError)
async def database_error_handler(_: Request, exc: DBAPIError):
    # Never let a database outage look like success: callers (and the agent) must not claim anything was saved.
    log.error("Database error: %s", exc.__class__.__name__, exc_info=exc)
    return JSONResponse(
        status_code=503,
        content={"ok": False, "error": "database_unavailable",
                 "message": "Our order system is having trouble right now, so nothing could be confirmed. "
                            "Please try again in a moment; if you were placing an order, check its status "
                            "before ordering again."},
    )


@app.exception_handler(RequestValidationError)
async def request_validation_handler(_: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={"ok": False, "error": "invalid_request", "message": "Invalid request.",
                 "details": [{"loc": e["loc"], "msg": e["msg"]} for e in exc.errors()]},
    )


@app.get("/api/health")
def health():
    s = get_settings()
    configured = bool(s.gemini_api_key) if s.llm_provider == "gemini" else bool(s.llm_api_key or "localhost" in s.llm_base_url)
    # "gemini_configured" kept for older frontends; it means "the AI provider is configured".
    return {"ok": True, "gemini_configured": configured, "llm_provider": s.llm_provider,
            "model": s.gemini_model if s.llm_provider == "gemini" else s.llm_model}


@app.get("/api/config")
def public_config():
    s = get_settings()
    return {"restaurant_name": s.restaurant_name, "assistant_name": s.assistant_name, "currency": s.currency_symbol,
            "tts_provider": s.tts_provider}


app.include_router(menu.router)
app.include_router(sessions.router)
app.include_router(chat.router)
app.include_router(admin.router)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(FRONTEND_DIR / "index.html")
