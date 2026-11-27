"""Conversational endpoints: text chat, voice chat, STT and TTS."""
import logging
from dataclasses import asdict

from fastapi import APIRouter, Body, File, Form, Response, UploadFile
from fastapi.concurrency import run_in_threadpool

from app.agent.gemini_agent import get_agent
from app.schemas import ChatRequest, TTSRequest
from app.services import session_service
from app.voice import stt, tts

router = APIRouter(prefix="/api", tags=["agent"])
log = logging.getLogger("app.client")


@router.post("/client-log", status_code=204)
async def client_log(body: dict = Body(...)):
    """Browser-side voice problems (speech recognition errors, fallbacks) so they show up in the server log."""
    fields = {k: str(body.get(k, ""))[:200] for k in ("event", "detail", "stt", "ua")}
    log.warning("client %(event)s detail=%(detail)s stt=%(stt)s ua=%(ua)s", fields)
    return Response(status_code=204)


@router.post("/chat")
async def chat(body: ChatRequest):
    session_service.validate_session_id(body.session_id)
    reply = await run_in_threadpool(get_agent().chat, body.session_id, body.message, body.language)
    return asdict(reply)


@router.post("/chat/{session_id}/reset")
def reset_conversation(session_id: str):
    session_service.validate_session_id(session_id)
    get_agent().reset(session_id)
    return {"ok": True}


@router.post("/voice/transcribe")
async def transcribe(audio: UploadFile = File(...), language: str | None = Form(default=None, max_length=10)):
    data = await audio.read()
    text = await run_in_threadpool(stt.transcribe, data, audio.content_type or "audio/wav", None, language)
    return {"ok": True, "transcript": text}


@router.post("/voice/chat")
async def voice_chat(session_id: str = Form(...), audio: UploadFile = File(...),
                     language: str | None = Form(default=None, max_length=10)):
    """Audio in -> transcript -> agent reply (text). Fetch speech via /voice/tts."""
    session_service.validate_session_id(session_id)
    data = await audio.read()
    transcript = await run_in_threadpool(stt.transcribe, data, audio.content_type or "audio/wav", None, language)
    if not transcript:
        return {"transcript": "", "reply": "Sorry, I couldn't hear anything. Please try again.",
                "session_id": session_id, "tool_calls": [], "cart": None, "order_id": None,
                "awaiting_confirmation": None}
    reply = await run_in_threadpool(get_agent().chat, session_id, transcript, language)
    return {"transcript": transcript, **asdict(reply)}


@router.post("/voice/tts")
async def text_to_speech(body: TTSRequest):
    audio = await run_in_threadpool(tts.synthesize, body.text, body.voice)
    return Response(content=audio, media_type=tts.audio_mime(audio))
