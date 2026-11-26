"""Customer & delivery details. Details are collected incrementally into the
session (so the agent never re-asks) and persisted to the customer profile."""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AgentSession, Customer
from app.services.errors import ValidationError

REQUIRED_FIELDS = ("name", "phone", "address")
OPTIONAL_FIELDS = ("landmark", "instructions")
FIELD_TO_COLUMN = {
    "name": "delivery_name",
    "phone": "delivery_phone",
    "address": "delivery_address",
    "landmark": "delivery_landmark",
    "instructions": "delivery_instructions",
}


def normalise_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone or "")
    # Accept Indian numbers with country code / trunk prefix: +91XXXXXXXXXX, 0XXXXXXXXXX
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if not (10 <= len(digits) <= 15):
        raise ValidationError(
            "Phone number must have 10 digits (country code optional).", code="invalid_phone"
        )
    return digits


def _clean_text(value, field: str, min_len: int, max_len: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) < min_len:
        raise ValidationError(f"{field.capitalize()} looks too short.", code=f"invalid_{field}")
    if len(text) > max_len:
        raise ValidationError(f"{field.capitalize()} is too long.", code=f"invalid_{field}")
    return text


def _validate(field: str, value) -> str:
    if field == "name":
        name = _clean_text(value, "name", 2, 120)
        if not re.search(r"[A-Za-zऀ-෿]", name):
            raise ValidationError("Name must contain letters.", code="invalid_name")
        return name
    if field == "phone":
        return normalise_phone(str(value))
    if field == "address":
        return _clean_text(value, "address", 8, 500)
    if field == "landmark":
        return _clean_text(value, "landmark", 2, 255)
    if field == "instructions":
        return _clean_text(value, "instructions", 1, 500)
    raise ValidationError(f"Unknown field {field}.")


def get_delivery_details(session: AgentSession) -> dict:
    details = {field: getattr(session, col) for field, col in FIELD_TO_COLUMN.items()}
    missing = [f for f in REQUIRED_FIELDS if not details.get(f)]
    return {
        "ok": True,
        "details": details,
        "missing_required_fields": missing,
        "complete": not missing,
        "customer_linked": session.customer_id is not None,
    }


def _link_customer(db: Session, session: AgentSession) -> None:
    phone = session.delivery_phone
    if not phone:
        return
    customer = db.scalar(select(Customer).where(Customer.phone == phone))
    if customer is None:
        if not session.delivery_name:
            return
        customer = Customer(name=session.delivery_name, phone=phone)
        db.add(customer)
    # Keep profile up to date with what the customer just told us.
    if session.delivery_name:
        customer.name = session.delivery_name
    if session.delivery_address:
        customer.address = session.delivery_address
    if session.delivery_landmark:
        customer.landmark = session.delivery_landmark
    db.flush()
    session.customer_id = customer.customer_id


def set_delivery_details(db: Session, session: AgentSession, **fields) -> dict:
    """Merge any provided fields into the session; invalid fields are reported,
    valid ones are still saved."""
    saved, errors = [], {}
    for field in REQUIRED_FIELDS + OPTIONAL_FIELDS:
        value = fields.get(field)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        try:
            setattr(session, FIELD_TO_COLUMN[field], _validate(field, value))
            saved.append(field)
        except ValidationError as exc:
            errors[field] = exc.message
    if not saved and not errors:
        raise ValidationError("No delivery details were provided.", code="no_details")
    _link_customer(db, session)
    db.commit()
    result = get_delivery_details(session)
    result["saved_fields"] = saved
    if errors:
        result["ok"] = False
        result["error"] = "validation_error"
        result["field_errors"] = errors
    return result


def require_complete_details(session: AgentSession) -> dict:
    details = get_delivery_details(session)
    if not details["complete"]:
        raise ValidationError(
            "Delivery details are incomplete.",
            code="delivery_details_missing",
            missing_required_fields=details["missing_required_fields"],
        )
    return details["details"]
