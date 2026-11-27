"""Customer & delivery details. Details are collected incrementally into the
session (so the agent never re-asks) and persisted to the customer profile."""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from datetime import datetime, timedelta, timezone

from app.config import get_settings
from app.models import AgentSession, Branch, Cart, CartItem, Customer, Fulfilment, Order, OrderStatus
from app.services import kitchen_service, location_service, pincode_service
from app.services.errors import ServiceError, ValidationError

REQUIRED_FIELDS = ("area", "name", "phone", "address")  # area first: check delivery before anything else
OPTIONAL_FIELDS = ("landmark", "instructions")
# stored as given (validated); `area`, `town` and `pincode` are resolved / checked separately
TEXT_FIELDS = ("name", "phone", "house_no", "street", "address", "landmark", "instructions")
FIELD_TO_COLUMN = {
    "name": "delivery_name",
    "phone": "delivery_phone",
    "house_no": "house_no",
    "street": "street",
    "address": "delivery_address",
    "landmark": "delivery_landmark",
    "instructions": "delivery_instructions",
    "area": "delivery_area",
    "village": "village",
    "town": "town",
    "pincode": "pincode",
}
DRAFT_WINDOW = timedelta(hours=2)  # an unfinished cart from a dropped call can be brought back this long


def salem_profile() -> bool:
    return get_settings().seed_profile == "salem"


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
    if field == "house_no":
        return _clean_text(value, "house_no", 1, 40)
    if field == "street":
        return _clean_text(value, "street", 2, 160)
    if field == "landmark":
        return _clean_text(value, "landmark", 2, 255)
    if field == "instructions":
        return _clean_text(value, "instructions", 1, 500)
    raise ValidationError(f"Unknown field {field}.")


PICKUP_REQUIRED_FIELDS = ("name", "phone")
PICKUP_WORDS = {"pickup", "pick up", "pick-up", "takeaway", "take away", "take-away", "collect", "self pickup",
                "parcel"}
DELIVERY_WORDS = {"delivery", "deliver", "home delivery", "door delivery"}


def is_pickup(session: AgentSession) -> bool:
    return session.fulfilment == Fulfilment.PICKUP


def required_fields(session: AgentSession) -> tuple[str, ...]:
    if is_pickup(session):
        return PICKUP_REQUIRED_FIELDS
    # Salem: a rider needs the PIN too (never guessed: the caller must say it).
    return REQUIRED_FIELDS + ("pincode",) if salem_profile() else REQUIRED_FIELDS


def get_delivery_details(session: AgentSession, db: Session | None = None) -> dict:
    details = {field: getattr(session, col) for field, col in FIELD_TO_COLUMN.items()}
    missing = [f for f in required_fields(session) if not details.get(f)]
    if is_pickup(session) and not session.branch_id:
        missing.append("pickup_branch")
    result = {
        "ok": True,
        "order_type": "takeaway" if is_pickup(session) else "delivery",
        "details": details,
        "missing_required_fields": missing,
        "complete": not missing,
        "customer_linked": session.customer_id is not None,
    }
    if session.branch_id and db is not None:
        branch = db.get(Branch, session.branch_id)
        if branch is not None and is_pickup(session):
            result["pickup_from"] = {"branch": branch.name, "city": branch.city, "address": branch.address}
        elif branch is not None:
            result["delivery_from"] = {
                "branch": branch.name, "city": branch.city,
                "distance_km": round(session.distance_km or 0, 1),
                "travel_minutes": location_service.travel_minutes(session.distance_km or 0),
            }
    return result


def _reset_quote(session: AgentSession) -> None:
    session.scheduled_for = None
    session.last_quote = None
    session.pending_action = None


def _pickup_branch(db: Session, text: str | None, session: AgentSession) -> Branch:
    branches = list(db.scalars(select(Branch).where(Branch.active.is_(True)).order_by(Branch.branch_id)))
    lowered = (text or "").lower()
    for alias, city in {"covai": "coimbatore", "kovai": "coimbatore", "cbe": "coimbatore", "madras": "chennai"}.items():
        if alias in lowered:
            lowered += " " + city
    if lowered.strip():
        for b in branches:
            words = {b.city.lower()} | {w for w in re.findall(r"[a-z]+", b.name.lower()) if w not in {"spice", "route"}}
            if any(w in lowered for w in words if len(w) > 2):
                return b
        # An area name: the nearest kitchen (no radius limit for takeaway).
        locality = location_service.resolve_locality(db, text)
        return location_service.nearest_branch(db, locality.lat, locality.lng)[0]
    if session.branch_id:
        current = db.get(Branch, session.branch_id)
        if current is not None and current.active:
            return current
    raise ValidationError(
        "Which kitchen would they like to collect from?", code="pickup_branch_missing",
        branches=[f"{b.name} ({b.city}): {b.address}" for b in branches])


def set_order_type(db: Session, session: AgentSession, order_type: str, branch: str | None = None) -> dict:
    """Switch between home delivery and takeaway (pickup from a branch)."""
    mode = " ".join(str(order_type or "").lower().replace("_", " ").split())
    if mode in PICKUP_WORDS:
        chosen = _pickup_branch(db, branch, session)
        if session.fulfilment != Fulfilment.PICKUP or session.branch_id != chosen.branch_id:
            _reset_quote(session)
        session.fulfilment = Fulfilment.PICKUP
        session.branch_id = chosen.branch_id
        session.distance_km = 0.0
        db.commit()
        return {"ok": True, "order_type": "takeaway", "branch": chosen.name, "city": chosen.city,
                "address": chosen.address, "hours": f"{chosen.open_time} to {chosen.close_time}",
                "message": "Takeaway saved: no delivery charge; we only need a name and phone number."}
    if mode in DELIVERY_WORDS:
        if is_pickup(session):
            _reset_quote(session)
            session.branch_id = None
        session.fulfilment = Fulfilment.DELIVERY
        area_error = None
        for text in (session.delivery_area, session.delivery_address):
            if not text:
                continue
            try:
                set_area(db, session, text)
                area_error = None
                break
            except ServiceError as exc:
                area_error = area_error or exc.to_dict()
        if area_error:
            _clear_area(session)
        db.commit()
        result = {"ok": True, **get_delivery_details(session, db)}
        if area_error:
            result["area_error"] = area_error
        return result
    raise ValidationError("order_type must be 'delivery' or 'takeaway'.", code="invalid_order_type")


def _clear_area(session: AgentSession) -> None:
    session.delivery_area = None
    session.locality_id = None
    session.branch_id = None
    session.distance_km = None


def set_area(db: Session, session: AgentSession, area_text: str) -> location_service.Route:
    """Resolve + route an area and store it on the session. A changed area makes any
    earlier time quote / schedule / pending confirmation stale, so those are cleared.
    A landmark ("near Sona College") resolves to the area it stands in and is kept as the landmark;
    a village alone raises village_needs_town (the town decides delivery and travel time)."""
    match, route = location_service.resolve_area_and_route(db, area_text)
    if match.landmark and not session.delivery_landmark:
        session.delivery_landmark = f"Near {match.landmark}"
    if match.village:
        session.village = match.village
    if match.locality.kind == "town":
        session.town = match.locality.name
    if session.locality_id != route.locality.locality_id or is_pickup(session):
        _reset_quote(session)
    session.fulfilment = Fulfilment.DELIVERY  # naming a delivery area means they want it delivered
    session.delivery_area = route.locality.name
    session.locality_id = route.locality.locality_id
    session.branch_id = route.branch.branch_id
    session.distance_km = route.distance_km
    return route


def check_area(db: Session, session: AgentSession, area: str) -> dict:
    route = set_area(db, session, area)
    db.commit()
    return {"ok": True, "deliverable": True, **route.to_dict(),
            "message": f"We deliver to {route.locality.name} from our {route.branch.city} kitchen."}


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
    saved, errors, area_error = [], {}, None
    for field in TEXT_FIELDS:
        value = fields.get(field)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        try:
            setattr(session, FIELD_TO_COLUMN[field], _validate(field, value))
            saved.append(field)
        except ValidationError as exc:
            errors[field] = exc.message

    area = fields.get("area")
    town = fields.get("town")
    village = fields.get("village")
    if isinstance(village, str) and village.strip():
        session.village = _clean_text(village, "village", 2, 120)
        saved.append("village")
    if is_pickup(session):
        # Takeaway: no routing now, but keep what they said in case they switch to delivery later.
        if isinstance(area, str) and area.strip():
            session.delivery_area = " ".join(area.split())[:120]
            session.locality_id = None
            saved.append("area")
    elif any(isinstance(v, str) and v.strip() for v in (area, town, village)):
        # A village given on its own goes through the same check (it asks for the nearest town).
        where = next(v for v in (area, town, village) if isinstance(v, str) and v.strip())
        try:
            try:
                set_area(db, session, where)
            except ServiceError as exc:
                if exc.code != "village_needs_town":
                    raise
                session.village = exc.details.get("village") or session.village  # remember it while asking
                if not (isinstance(town, str) and town.strip()):
                    raise
                set_area(db, session, town)  # the nearest town decides delivery and travel time
            saved.append("area")
        except ServiceError as exc:
            errors["area"] = exc.message
            area_error = exc.to_dict()
    elif "address" in saved:
        # Work the area out from the address when the customer didn't name it separately.
        try:
            set_area(db, session, session.delivery_address)
            saved.append("area")
        except ServiceError as exc:
            if exc.code == "out_of_service_area":  # worth telling; "unknown area" just means ask for it
                _clear_area(session)
                errors["area"] = exc.message
                area_error = exc.to_dict()
    pin_check = None
    pincode = fields.get("pincode")
    if pincode not in (None, ""):
        pin_check = pincode_service.validate(db, pincode, session.delivery_area, session.town)
        if pin_check["status"] == "invalid_pin":
            errors["pincode"] = pin_check["message"]
        else:
            session.pincode = pin_check["pincode"]
            session.pincode_verified = pin_check["status"] == "verified"
            saved.append("pincode")
    elif session.pincode and "area" in saved:  # area changed after the PIN: check the pair again
        pin_check = pincode_service.validate(db, session.pincode, session.delivery_area, session.town)
        session.pincode_verified = pin_check["status"] == "verified"
    structured = {"house_no", "street", "pincode", "area", "village"}
    if (session.house_no or session.street) and (structured | {"address"}) & set(saved):
        # rebuilt from the parts whenever any of them changes (a free-text "21 Gandhi Road" would lose area + PIN)
        session.delivery_address = compose_address(session)
    if not saved and not errors:
        raise ValidationError("No delivery details were provided.", code="no_details")
    _link_customer(db, session)
    db.commit()
    result = get_delivery_details(session, db)
    result["saved_fields"] = saved
    if pin_check and pin_check["status"] != "verified":
        result["pincode_check"] = pin_check
    if "phone" in saved and session.delivery_phone:
        active = active_orders_for_phone(db, session.delivery_phone, exclude_session=session.session_id)
        if active:
            result["active_orders"] = active
            result["active_orders_note"] = ("This caller already has these orders. Tell them briefly and ask whether "
                                            "they want to track, change or cancel one, or place a new order.")
        draft = unfinished_cart_for_phone(db, session.delivery_phone, exclude_session=session.session_id)
        if draft:
            result["unfinished_cart"] = draft
            result["unfinished_cart_note"] = ("They left these items in an earlier call. Ask if they want them back; "
                                              "if yes, call restore_draft.")
    if ("address" in saved and not is_pickup(session) and not re.search(r"[0-9]", session.delivery_address or "")
            and not session.delivery_landmark):
        result["address_check"] = ("No door / flat / house number in this address. Ask for it (or a landmark the "
                                   "rider can find), then read the full address back to confirm.")
    if errors:
        result["ok"] = False
        result["error"] = area_error["error"] if area_error and len(errors) == 1 else "validation_error"
        result["field_errors"] = errors
        if area_error:
            result["area_error"] = area_error
    return result


def compose_address(session: AgentSession) -> str:
    """Builds "12, Gandhi Road, Hasthampatti, Salem 636007" from the structured parts the caller gave."""
    parts = [session.house_no, session.street, session.village, session.delivery_area]
    if session.town and session.town != session.delivery_area:
        parts.append(session.town)
    text = ", ".join(p for p in parts if p)
    if salem_profile() and "salem" not in text.lower():
        text += ", Salem"
    if session.pincode:
        text += f" {session.pincode}"
    return text.strip(", ")


def active_orders_for_phone(db: Session, phone: str, exclude_session: str | None = None) -> list[dict]:
    """The caller's orders that are still in progress (spec: check before creating a new one)."""
    from sqlalchemy.orm import joinedload

    stmt = (select(Order).where(Order.delivery_phone == phone, Order.order_status.in_(OrderStatus.ACTIVE))
            .options(joinedload(Order.items)).order_by(Order.created_at.desc()).limit(3))
    now = kitchen_service.current_time()
    out = []
    for order in db.scalars(stmt).unique():
        if exclude_session and order.session_id == exclude_session:
            continue
        eta = kitchen_service.aware(order.estimated_delivery_at)
        out.append({
            "order_id": order.order_id, "status": order.order_status,
            "items": ", ".join(f"{i.quantity} x {i.food_name}" for i in order.items),
            "total_amount": float(order.total_amount),
            **({"delivery_time": kitchen_service.fmt_when(eta, now)} if eta else {}),
        })
    return out


def _draft_cart(db: Session, phone: str, exclude_session: str | None) -> Cart | None:
    since = datetime.now(timezone.utc) - DRAFT_WINDOW
    stmt = (select(Cart).join(AgentSession, AgentSession.session_id == Cart.session_id)
            .where(AgentSession.delivery_phone == phone, AgentSession.updated_at >= since)
            .order_by(AgentSession.updated_at.desc()))
    for cart in db.scalars(stmt):
        if cart.session_id != exclude_session and cart.items:
            return cart
    return None


def unfinished_cart_for_phone(db: Session, phone: str, exclude_session: str | None = None) -> list[dict] | None:
    cart = _draft_cart(db, phone, exclude_session)
    if cart is None:
        return None
    return [{"food_name": line.menu_item.food_name, "quantity": line.quantity,
             **({"note": line.note} if line.note else {})} for line in cart.items]


def restore_draft(db: Session, session: AgentSession) -> dict:
    """Bring back the cart this caller left in an earlier (dropped) call, merged into the current cart."""
    from app.services import cart_service

    if not session.delivery_phone:
        raise ValidationError("I need the caller's mobile number first.", code="phone_needed")
    old = _draft_cart(db, session.delivery_phone, session.session_id)
    if old is None:
        raise ValidationError("There's no unfinished order to bring back.", code="no_draft")
    cart = cart_service.get_or_create_cart(db, session)
    current = {line.food_id: line for line in cart.items}
    for line in list(old.items):
        if line.food_id in current:
            current[line.food_id].quantity += line.quantity
        else:
            cart.items.append(CartItem(food_id=line.food_id, quantity=line.quantity, note=line.note,
                                       menu_item=line.menu_item))
        old.items.remove(line)  # moved, so it can't be restored twice
    db.commit()
    db.expire(cart, ["items"])
    return {"ok": True, "action": "draft_restored", "cart": cart_service.view_cart(db, session)}


def require_complete_details(session: AgentSession) -> dict:
    details = get_delivery_details(session)
    if details["complete"] and not session.branch_id:  # area text without routing (legacy session)
        details["missing_required_fields"] = ["area"]
        details["complete"] = False
    if not details["complete"]:
        raise ValidationError(
            "Delivery details are incomplete.",
            code="delivery_details_missing",
            missing_required_fields=details["missing_required_fields"],
        )
    return details["details"]
