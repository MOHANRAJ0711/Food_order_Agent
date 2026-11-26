"""Conversation sessions and the confirmation (pending action) mechanism.

Irreversible actions (place order, cancel order, clear cart) are two-step:
1. `set_pending` stores what is about to happen plus a fingerprint of the state
   and returns a one-time token.
2. The action executes only when the same token is presented AND the state
   fingerprint is unchanged. The agent layer additionally requires the
   confirmation to come in a *later* user turn than the request, so the LLM
   cannot confirm on the customer's behalf within one turn.
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AgentSession
from app.services.errors import ValidationError

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def validate_session_id(session_id: str) -> str:
    if not session_id or not SESSION_ID_RE.match(session_id):
        raise ValidationError(
            "Invalid session id (8-64 chars: letters, digits, '-' or '_').", code="invalid_session_id"
        )
    return session_id


def get_or_create_session(db: Session, session_id: str, lock: bool = False) -> AgentSession:
    validate_session_id(session_id)
    stmt = select(AgentSession).where(AgentSession.session_id == session_id)
    if lock:
        stmt = stmt.with_for_update()
    session = db.scalar(stmt)
    if session is None:
        session = AgentSession(session_id=session_id, turn_count=0)
        db.add(session)
        db.flush()
    return session


def begin_turn(db: Session, session: AgentSession) -> int:
    session.turn_count = (session.turn_count or 0) + 1
    db.flush()
    return session.turn_count


def set_pending(session: AgentSession, action: str, fingerprint: str, data: dict | None = None) -> str:
    token = secrets.token_urlsafe(12)
    session.pending_action = {
        "action": action,
        "token": token,
        "fingerprint": fingerprint,
        "turn": session.turn_count or 0,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data": data or {},
    }
    return token


def get_pending(session: AgentSession, action: str) -> dict | None:
    pending = session.pending_action
    if pending and pending.get("action") == action:
        return pending
    return None


def clear_pending(session: AgentSession) -> None:
    session.pending_action = None
