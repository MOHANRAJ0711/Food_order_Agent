"""Hand-off to a human: complaints, upset callers, or anything the agent can't do."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AgentSession, SupportRequest
from app.services.errors import ValidationError


def request_human(db: Session, session: AgentSession, reason: str, order_id: str | None = None) -> dict:
    reason = " ".join(str(reason or "").split())[:500]
    if not reason:
        raise ValidationError("Say briefly why the customer needs a person.", code="reason_missing")
    s = get_settings()
    req = SupportRequest(session_id=session.session_id, phone=session.delivery_phone,
                         order_id=(order_id or session.last_order_id), reason=reason)
    db.add(req)
    db.commit()
    result = {"ok": True, "request_id": req.request_id, "support_phone": s.support_phone}
    if session.delivery_phone:
        # Spec: explain the next step without promising a call-back the staff haven't confirmed.
        result["message"] = (f"Tell them you've passed their request and number ({session.delivery_phone}) to our "
                             "staff, who will contact them. Don't promise a time." +
                             (f" They can also call us on {s.support_phone}." if s.support_phone else ""))
    else:
        result["message"] = ("Ask for their mobile number (save it with set_delivery_details) so our staff can "
                             "contact them; don't promise a time." +
                             (f" They can also call us on {s.support_phone}." if s.support_phone else ""))
    return result


def list_requests(db: Session, status: str | None = "open") -> dict:
    stmt = select(SupportRequest).order_by(SupportRequest.created_at.desc()).limit(100)
    if status:
        stmt = stmt.where(SupportRequest.status == status)
    return {"ok": True, "requests": [
        {"request_id": r.request_id, "phone": r.phone, "order_id": r.order_id, "reason": r.reason,
         "status": r.status, "created_at": r.created_at.isoformat()} for r in db.scalars(stmt)]}
