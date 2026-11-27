"""Order placement, tracking, history and cancellation."""
from __future__ import annotations

import hashlib
import json
import secrets
import string
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

import re

from app.config import get_settings
from app.models import AgentSession, Branch, CartItem, MenuItem, Order, OrderItem, OrderStatus
from app.services import (
    billing_service,
    cart_service,
    customer_service,
    kitchen_service,
    location_service,
    session_service,
)
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.formatting import money, money_out

ORDER_ID_ALPHABET = string.ascii_uppercase + string.digits
STATUS_SEQUENCE = [
    OrderStatus.PENDING,
    OrderStatus.SCHEDULED,
    OrderStatus.CONFIRMED,
    OrderStatus.PREPARING,
    OrderStatus.READY,
    OrderStatus.OUT_FOR_DELIVERY,
    OrderStatus.READY_FOR_PICKUP,
    OrderStatus.DELIVERED,
]


# ---------------------------------------------------------------- helpers
def _generate_order_id(db: Session) -> str:
    for _ in range(10):
        candidate = "ORD-" + datetime.now(timezone.utc).strftime("%y%m%d") + "-" + "".join(
            secrets.choice(ORDER_ID_ALPHABET) for _ in range(5)
        )
        if db.get(Order, candidate) is None:
            return candidate
    raise ConflictError("Could not allocate an order id, please retry.", code="order_id_collision")


def _fingerprint(db: Session, session: AgentSession) -> str:
    lines = sorted((line.food_id, line.quantity, line.note or "") for line in cart_service.cart_lines(db, session))
    payload = {
        "items": lines,
        "fulfilment": session.fulfilment or "delivery",
        "delivery": customer_service.get_delivery_details(session)["details"],
        "coupon": session.coupon_code,
        "branch": session.branch_id,
        "scheduled_for": _aware(session.scheduled_for).isoformat() if session.scheduled_for else None,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _expected_status(order: Order, now: datetime) -> str:
    """Where the kitchen schedule says this order should be right now."""
    if order.kitchen_ready_at is None:  # orders placed before kitchen scheduling existed
        elapsed = (now - _aware(order.created_at)).total_seconds() / 60
        if elapsed >= order.estimated_delivery_minutes:
            return OrderStatus.DELIVERED
        if elapsed >= max(order.estimated_delivery_minutes - 30, 5):
            return OrderStatus.OUT_FOR_DELIVERY
        return OrderStatus.PREPARING if elapsed >= 2 else OrderStatus.CONFIRMED
    start, ready = _aware(order.kitchen_start_at), _aware(order.kitchen_ready_at)
    if order.fulfilment == "pickup":  # waits at the counter until staff mark it collected (Delivered)
        if now >= _aware(order.estimated_delivery_at):
            return OrderStatus.READY_FOR_PICKUP
        return OrderStatus.PREPARING if now >= start else OrderStatus.CONFIRMED
    if now >= _aware(order.estimated_delivery_at):
        return OrderStatus.DELIVERED
    if now >= ready + timedelta(minutes=get_settings().packing_minutes):
        return OrderStatus.OUT_FOR_DELIVERY
    if now >= ready:
        return OrderStatus.READY  # cooked; being packed for the rider
    if now >= start:
        return OrderStatus.PREPARING
    return OrderStatus.SCHEDULED if order.order_type == "scheduled" else OrderStatus.CONFIRMED


def _advance_status(db: Session, order: Order) -> None:
    """Demo realism: move status forward along the kitchen schedule. Never moves an
    order backwards and never touches cancelled/delivered orders."""
    if not get_settings().simulate_order_progress:
        return
    if order.order_status not in STATUS_SEQUENCE or order.order_status == OrderStatus.DELIVERED:
        return
    target = _expected_status(order, kitchen_service.current_time())
    if STATUS_SEQUENCE.index(target) > STATUS_SEQUENCE.index(order.order_status):
        order.order_status = target
        db.commit()


def order_dict(order: Order, include_items: bool = True) -> dict:
    created = _aware(order.created_at)
    eta = _aware(order.estimated_delivery_at) or created + timedelta(minutes=order.estimated_delivery_minutes)
    now = kitchen_service.current_time()
    data = {
        "order_id": order.order_id,
        "status": order.order_status,
        "created_at": created.isoformat(),
        "subtotal": money_out(order.subtotal),
        "discount": money_out(order.discount),
        "tax": money_out(order.tax),
        "delivery_charge": money_out(order.delivery_charge),
        "total_amount": money_out(order.total_amount),
        "coupon_code": order.coupon_code,
        "estimated_delivery_minutes": order.estimated_delivery_minutes,
        "estimated_delivery_at": eta.isoformat(),
        "estimated_delivery_time": kitchen_service.fmt_when(eta, now),
        "order_type": order.order_type or "asap",
        "fulfilment": "takeaway" if order.fulfilment == "pickup" else "delivery",
        "scheduled_for": _aware(order.scheduled_for).isoformat() if order.scheduled_for else None,
        "kitchen_ready_at": _aware(order.kitchen_ready_at).isoformat() if order.kitchen_ready_at else None,
        "branch_id": order.branch_id,
        "branch": (order.timing_breakdown or {}).get("branch"),
        "area": order.delivery_area,
        "distance_km": round(order.distance_km, 1) if order.distance_km is not None else None,
        "timing": (order.timing_breakdown or {}).get("explanation"),
        "cancellable": order.order_status in OrderStatus.CANCELLABLE and _cancel_block_reason(order, now) is None,
        "delivery": {
            "name": order.delivery_name,
            "address": order.delivery_address,
            "landmark": order.delivery_landmark,
            "instructions": order.delivery_instructions,
        },
    }
    if include_items:
        data["items"] = [
            {
                "food_id": it.food_id,
                "food_name": it.food_name,
                "quantity": it.quantity,
                "unit_price": money_out(it.unit_price),
                "total_price": money_out(it.total_price),
                **({"note": it.note} if it.note else {}),
            }
            for it in order.items
        ]
    return data


def normalise_order_id(raw: str | None) -> str:
    """Order ids as callers say them: "O R D 2 6 1 1 2 7 3 6 Y I C", "ord 261127 36yic" -> ORD-261127-36YIC."""
    text = (raw or "").strip().upper()
    compact = re.sub(r"[^A-Z0-9]", "", text)
    if compact.startswith("ORD") and len(compact) == 14 and compact[3:9].isdigit():
        return f"ORD-{compact[3:9]}-{compact[9:]}"
    return text


def _load_order(db: Session, order_id: str) -> Order:
    order_id = normalise_order_id(order_id)
    if not order_id:
        raise ValidationError("order_id is required.", code="missing_order_id")
    order = db.scalar(select(Order).where(Order.order_id == order_id).options(joinedload(Order.items)))
    if order is None:
        raise NotFoundError(f"No order found with id {order_id}.", code="order_not_found")
    return order


def _owns(session: AgentSession, order: Order, phone: str | None = None) -> bool:
    if order.session_id == session.session_id:
        return True
    if session.customer_id and order.customer_id == session.customer_id:
        return True
    if phone:
        try:
            return customer_service.normalise_phone(phone) == order.delivery_phone
        except ValidationError:
            return False
    return False


# ---------------------------------------------------------------- planning
def _session_branch(db: Session, session: AgentSession, lock: bool = False) -> Branch:
    if not session.branch_id:
        raise ValidationError("We need the delivery area first.", code="delivery_details_missing",
                              missing_required_fields=["area"])
    stmt = select(Branch).where(Branch.branch_id == session.branch_id)
    if lock:  # serialise every confirmation at this branch (Postgres row lock; a no-op on SQLite)
        stmt = stmt.with_for_update()
    branch = db.scalar(stmt)
    if branch is None or not branch.active:
        raise ValidationError("That branch is not taking orders right now.", code="branch_unavailable")
    return branch


def plan_for_session(db: Session, session: AgentSession, lock: bool = False) -> kitchen_service.Plan:
    lines = cart_service.cart_lines(db, session)
    if not lines:
        raise ValidationError("The cart is empty.", code="cart_empty")
    branch = _session_branch(db, session, lock=lock)
    pickup = customer_service.is_pickup(session)
    distance = 0.0 if pickup else (session.distance_km or 0.0)
    return kitchen_service.plan_order(
        db, branch, [(line.menu_item, line.quantity) for line in lines], distance,
        0 if pickup else location_service.travel_minutes(distance),
        scheduled_for=_aware(session.scheduled_for) if session.scheduled_for else None,
        area=None if pickup else session.delivery_area, pickup=pickup,
    )


def estimate_time(db: Session, session: AgentSession) -> dict:
    """Delivery time for the current cart and area without staging an order."""
    plan = plan_for_session(db, session)
    session.last_quote = plan.to_dict()
    db.commit()
    return {"ok": True, "timing": session.last_quote}


def schedule_delivery(db: Session, session: AgentSession, when: datetime) -> dict:
    """Validate a requested delivery date/time against hours and capacity, then store it."""
    previous = session.scheduled_for
    session.scheduled_for = when
    try:
        plan = plan_for_session(db, session)
    except Exception:
        session.scheduled_for = previous
        raise
    session.pending_action = None
    session.last_quote = plan.to_dict()
    db.commit()
    return {"ok": True, "scheduled": True, "timing": session.last_quote,
            "message": "Delivery slot is possible and saved. Continue with place_order to confirm."}


def clear_schedule(db: Session, session: AgentSession) -> dict:
    session.scheduled_for = None
    session.last_quote = None
    session.pending_action = None
    db.commit()
    return {"ok": True, "scheduled": False, "message": "Back to delivering as soon as possible."}


# ---------------------------------------------------------------- placement
def prepare_order(db: Session, session: AgentSession) -> dict:
    """Validate everything and stage the order for confirmation."""
    lines = cart_service.cart_lines(db, session)
    if not lines:
        raise ValidationError("The cart is empty.", code="cart_empty")
    unavailable = [line.menu_item.food_name for line in lines if not line.menu_item.availability]
    if unavailable:
        raise ValidationError(
            f"These items are no longer available: {', '.join(unavailable)}. Remove them first.",
            code="items_unavailable",
            unavailable_items=unavailable,
        )
    details = customer_service.require_complete_details(session)
    plan = plan_for_session(db, session)
    bill = billing_service.calculate_bill(db, session)
    fingerprint = _fingerprint(db, session)
    timing = plan.to_dict()
    token = session_service.set_pending(
        session, "place_order", fingerprint,
        {"total_amount": bill["total_amount"], "delivery_at": timing["delivery_at"]},
    )
    session.last_quote = timing
    db.commit()
    return {
        "ok": True,
        "status": "awaiting_confirmation",
        "confirmation_token": token,
        "bill": bill,
        "delivery_details": details,
        "timing": timing,
        "message": "Read the items, total, delivery address and delivery time (briefly, from timing.explanation) "
                   "to the customer and ask them to confirm.",
    }


def place_order(db: Session, session_id: str, confirmation_token: str) -> dict:
    # Lock the session row so concurrent submissions serialise (Postgres).
    session = session_service.get_or_create_session(db, session_id, lock=True)

    if confirmation_token and confirmation_token == session.last_confirmation_token and session.last_order_id:
        order = _load_order(db, session.last_order_id)
        return {"ok": True, "duplicate_submission": True, "order": order_dict(order),
                "message": "This order was already placed."}

    pending = session_service.get_pending(session, "place_order")
    if not pending or pending["token"] != confirmation_token:
        raise ConflictError(
            "No order awaiting confirmation (or token mismatch). Prepare the order again.",
            code="confirmation_required",
        )
    if pending["fingerprint"] != _fingerprint(db, session):
        session_service.clear_pending(session)
        db.commit()
        raise ConflictError(
            "The cart or delivery details changed since the bill was confirmed. Please review again.",
            code="order_changed",
        )

    # Re-validate against live data.
    lines = cart_service.cart_lines(db, session)
    unavailable = [line.menu_item.food_name for line in lines if not line.menu_item.availability]
    if not lines:
        raise ValidationError("The cart is empty.", code="cart_empty")
    if unavailable:
        raise ValidationError(
            f"These items just became unavailable: {', '.join(unavailable)}.",
            code="items_unavailable", unavailable_items=unavailable,
        )
    details = customer_service.require_complete_details(session)
    bill = billing_service.calculate_bill(db, session)
    if bill["total_amount"] != pending["data"].get("total_amount"):
        session_service.clear_pending(session)
        db.commit()
        raise ConflictError("Prices changed since confirmation. Please review the new bill.", code="price_changed")
    if session.customer_id is None:  # safety net; set_delivery_details links it
        raise ValidationError("Customer profile missing.", code="delivery_details_missing")

    # Lock the branch, then re-plan against live kitchen bookings and the clock:
    # simultaneous confirmations queue behind each other, and hours are re-checked.
    plan = plan_for_session(db, session, lock=True)
    settings = get_settings()
    quoted = pending["data"].get("delivery_at")
    if quoted:
        quoted_at = datetime.fromisoformat(quoted)
        slip = (plan.delivery_at - quoted_at).total_seconds() / 60
        if slip > settings.schedule_recheck_tolerance_min:
            session_service.clear_pending(session)
            db.commit()
            new_time = plan.to_dict()["delivery_time"]
            raise ConflictError(
                f"The kitchen got busier since the quote: delivery is now around {new_time} instead of "
                f"{kitchen_service.fmt_when(quoted_at)}. Tell the customer and ask them to confirm again.",
                code="schedule_changed", new_delivery_time=new_time,
            )
    timing = plan.to_dict()
    order = Order(
        order_id=_generate_order_id(db),
        customer_id=session.customer_id,
        session_id=session.session_id,
        subtotal=money(bill["subtotal"]),
        tax=money(bill["tax"]),
        delivery_charge=money(bill["delivery_charge"]),
        discount=money(bill["discount"]),
        total_amount=money(bill["total_amount"]),
        coupon_code=bill["coupon_code"],
        order_status=OrderStatus.SCHEDULED if plan.order_type == "scheduled" else OrderStatus.CONFIRMED,
        delivery_name=details["name"],
        delivery_phone=details["phone"],
        delivery_address=(f"Takeaway from {plan.branch.name}, {plan.branch.address}" if plan.pickup
                          else details["address"]),
        delivery_landmark=details.get("landmark"),
        delivery_instructions=details.get("instructions"),
        estimated_delivery_minutes=plan.minutes_from_now(),
        branch_id=plan.branch.branch_id,
        locality_id=session.locality_id,
        delivery_area=session.delivery_area,
        distance_km=plan.distance_km,
        order_type=plan.order_type,
        fulfilment="pickup" if plan.pickup else "delivery",
        pincode=session.pincode,
        pincode_verified=session.pincode_verified,
        village=session.village,
        town=session.town,
        scheduled_for=plan.delivery_at if plan.order_type == "scheduled" else None,
        kitchen_start_at=plan.kitchen_start_at,
        kitchen_ready_at=plan.kitchen_ready_at,
        estimated_delivery_at=plan.delivery_at,
        timing_breakdown=timing,
    )
    for line in lines:
        unit = money(line.menu_item.price)
        order.items.append(
            OrderItem(
                food_id=line.food_id,
                food_name=line.menu_item.food_name,
                quantity=line.quantity,
                unit_price=unit,
                total_price=unit * line.quantity,
                note=line.note,
            )
        )
    kitchen_service.book(db, order, plan)
    db.add(order)
    cart_service.empty_cart(db, session)
    session_service.clear_pending(session)
    session.coupon_code = None
    session.scheduled_for = None
    session.last_quote = None
    session.last_order_id = order.order_id
    session.last_confirmation_token = confirmation_token
    db.commit()
    return {"ok": True, "order": order_dict(order), "message": "Order placed successfully."}


# ---------------------------------------------------------------- tracking
MAX_LOOKUP_FAILURES = 5
NOT_FOUND_FOR_YOU = ("I couldn't find an order with that number and mobile number. Ask the caller to check both "
                     "(the order number starts with ORD) - never say whether the order number itself exists.")


def _lookup_failed(db: Session, session: AgentSession) -> NotFoundError | ConflictError:
    session.lookup_failures = (session.lookup_failures or 0) + 1
    db.commit()
    if session.lookup_failures >= MAX_LOOKUP_FAILURES:
        return ConflictError("Too many attempts to look up an order on this call. Offer to pass the caller to our "
                             "staff (request_human_support).", code="lookup_limit_reached")
    return NotFoundError(NOT_FOUND_FOR_YOU, code="order_not_found")


def track_order(db: Session, session: AgentSession, order_id: str | None = None, phone: str | None = None) -> dict:
    if order_id:
        if (session.lookup_failures or 0) >= MAX_LOOKUP_FAILURES:
            raise _lookup_failed(db, session)
        try:
            order = _load_order(db, order_id)
        except NotFoundError:
            raise _lookup_failed(db, session)  # same answer as "not yours": no probing for valid order numbers
        if not _owns(session, order, phone):
            raise _lookup_failed(db, session)
    else:
        filters = [Order.session_id == session.session_id]
        if session.customer_id:
            filters.append(Order.customer_id == session.customer_id)
        candidates = list(
            db.scalars(
                select(Order).where(or_(*filters)).options(joinedload(Order.items))
                .order_by(Order.created_at.desc()).limit(10)
            ).unique()
        )
        if not candidates:
            raise NotFoundError(
                "No orders found for this session. Ask for the order id or the phone number.",
                code="no_orders",
            )
        for c in candidates:
            _advance_status(db, c)
        active = [c for c in candidates if c.order_status in OrderStatus.ACTIVE]
        order = active[0] if active else candidates[0]
    _advance_status(db, order)
    return {"ok": True, "order": order_dict(order)}


def get_order_history(db: Session, session: AgentSession, limit: int = 10) -> dict:
    if session.customer_id is None:
        orders_q = select(Order).where(Order.session_id == session.session_id)
    else:
        orders_q = select(Order).where(
            or_(Order.customer_id == session.customer_id, Order.session_id == session.session_id)
        )
    orders = list(
        db.scalars(orders_q.options(joinedload(Order.items)).order_by(Order.created_at.desc()).limit(limit)).unique()
    )
    for o in orders:
        _advance_status(db, o)
    result = {"ok": True, "orders": [order_dict(o) for o in orders], "count": len(orders)}
    if not orders and session.customer_id is None:
        result["message"] = "No orders in this session. Ask for the customer's phone number to look up past orders."
    return result


# ---------------------------------------------------------------- cancellation
def _cancel_block_reason(order: Order, now: datetime) -> str | None:
    """Big advance orders can't be cancelled close to delivery: the kitchen has
    already bought ingredients and arranged cooks."""
    if order.order_type != "scheduled" or not order.scheduled_for:
        return None
    if not (order.timing_breakdown or {}).get("is_bulk"):
        return None
    hours = get_settings().bulk_cancel_cutoff_hours
    if now >= _aware(order.scheduled_for) - timedelta(hours=hours):
        return (f"Big advance orders can only be cancelled up to {hours} hours before delivery, "
                "because the ingredients and cooks are already arranged.")
    return None


def _ensure_cancel_allowed(order: Order) -> None:
    reason = _cancel_block_reason(order, kitchen_service.current_time())
    if reason:
        raise ConflictError(reason + " Apologise kindly and suggest they call the restaurant.",
                            code="cancel_cutoff_passed", status=order.order_status)


def prepare_cancellation(db: Session, session: AgentSession, order_id: str) -> dict:
    order = _load_order(db, order_id)
    if not _owns(session, order):
        raise NotFoundError("No order with that id was found for you.", code="order_not_found")
    _advance_status(db, order)
    if order.order_status not in OrderStatus.CANCELLABLE:
        raise ConflictError(
            f"Order {order.order_id} is '{order.order_status}' and can no longer be cancelled.",
            code="not_cancellable", status=order.order_status,
        )
    _ensure_cancel_allowed(order)
    token = session_service.set_pending(session, "cancel_order", order.order_id)
    db.commit()
    return {
        "ok": True,
        "status": "awaiting_confirmation",
        "confirmation_token": token,
        "order": order_dict(order),
        "message": "Ask the customer to confirm the cancellation.",
    }


def cancel_order(db: Session, session: AgentSession, order_id: str, confirmation_token: str | None = None,
                 skip_token: bool = False) -> dict:
    order = _load_order(db, order_id)
    if not _owns(session, order):
        raise NotFoundError("No order with that id was found for you.", code="order_not_found")
    if not skip_token:
        pending = session_service.get_pending(session, "cancel_order")
        if not pending or pending["token"] != confirmation_token or pending["fingerprint"] != order.order_id:
            raise ConflictError("Cancellation must be confirmed first.", code="confirmation_required")
    _advance_status(db, order)
    if order.order_status == OrderStatus.CANCELLED:
        return {"ok": True, "order": order_dict(order), "message": "Order was already cancelled."}
    if order.order_status not in OrderStatus.CANCELLABLE:
        raise ConflictError(
            f"Order is '{order.order_status}' and can no longer be cancelled.",
            code="not_cancellable", status=order.order_status,
        )
    _ensure_cancel_allowed(order)
    order.order_status = OrderStatus.CANCELLED  # its kitchen bookings stop counting: capacity is freed
    session_service.clear_pending(session)
    db.commit()
    return {"ok": True, "order": order_dict(order), "message": "Order cancelled."}


# ---------------------------------------------------------------- changing a placed order
def _editable(order: Order) -> None:
    now = kitchen_service.current_time()
    if order.order_status not in (OrderStatus.CONFIRMED, OrderStatus.SCHEDULED):
        raise ConflictError(
            f"Order {order.order_id} is '{order.order_status}', so it can't be changed any more.",
            code="not_editable", status=order.order_status)
    if order.kitchen_start_at and now >= _aware(order.kitchen_start_at):
        raise ConflictError("The kitchen has already started cooking this order, so it can't be changed now.",
                            code="not_editable", status=OrderStatus.PREPARING)
    _ensure_cancel_allowed(order)


def prepare_edit(db: Session, session: AgentSession, order_id: str) -> dict:
    """Step 1 of changing a placed order (add / remove / change items)."""
    order = _load_order(db, order_id)
    if not _owns(session, order):
        raise NotFoundError("No order with that id was found for you.", code="order_not_found")
    _advance_status(db, order)
    _editable(order)
    token = session_service.set_pending(session, "edit_order", order.order_id)
    db.commit()
    return {"ok": True, "status": "awaiting_confirmation", "confirmation_token": token, "order": order_dict(order),
            "message": "To change it, the order is reopened in the cart and must be confirmed again, getting a new "
                       "order id and a fresh delivery time. Ask the customer if that's okay."}


def edit_order(db: Session, session: AgentSession, order_id: str) -> dict:
    """Step 2: cancel the order (freeing its kitchen slot) and put its items back in the cart."""
    order = _load_order(db, order_id)
    if not _owns(session, order):
        raise NotFoundError("No order with that id was found for you.", code="order_not_found")
    _advance_status(db, order)
    _editable(order)
    cart = cart_service.get_or_create_cart(db, session)
    in_cart = {line.food_id: line for line in cart.items}  # extras the customer already asked for stay
    for it in order.items:  # one transaction: the order is only released if its items are back in the cart
        if it.food_id in in_cart:
            in_cart[it.food_id].quantity += it.quantity
            in_cart[it.food_id].note = in_cart[it.food_id].note or it.note
        else:
            cart.items.append(CartItem(food_id=it.food_id, quantity=it.quantity, note=it.note,
                                       menu_item=db.get(MenuItem, it.food_id)))
    order.order_status = OrderStatus.CANCELLED
    session.coupon_code = order.coupon_code
    session.fulfilment = order.fulfilment or "delivery"
    session.branch_id = order.branch_id
    session.scheduled_for = order.scheduled_for if order.order_type == "scheduled" else None
    session_service.clear_pending(session)
    db.commit()
    db.expire(cart, ["items"])
    return {"ok": True, "reopened_order_id": order.order_id, "cart": cart_service.view_cart(db, session),
            "message": f"Order {order.order_id} is reopened in the cart. Make the customer's changes, then place the "
                       "order again (it gets a new order id)."}


# ---------------------------------------------------------------- admin
def update_status(db: Session, order_id: str, status: str) -> dict:
    match = next((s for s in OrderStatus.ALL if s.lower() == (status or "").strip().lower()), None)
    if match is None:
        raise ValidationError(f"Status must be one of: {', '.join(OrderStatus.ALL)}.", code="invalid_status")
    order = _load_order(db, order_id)
    order.order_status = match
    db.commit()
    return {"ok": True, "order": order_dict(order)}
