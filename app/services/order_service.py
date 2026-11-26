"""Order placement, tracking, history and cancellation."""
from __future__ import annotations

import hashlib
import json
import secrets
import string
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

from app.config import get_settings
from app.models import AgentSession, Order, OrderItem, OrderStatus
from app.services import billing_service, cart_service, customer_service, session_service
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.formatting import money, money_out

ORDER_ID_ALPHABET = string.ascii_uppercase + string.digits
STATUS_SEQUENCE = [
    OrderStatus.PENDING,
    OrderStatus.CONFIRMED,
    OrderStatus.PREPARING,
    OrderStatus.OUT_FOR_DELIVERY,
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
    lines = sorted((line.food_id, line.quantity) for line in cart_service.cart_lines(db, session))
    payload = {
        "items": lines,
        "delivery": customer_service.get_delivery_details(session)["details"],
        "coupon": session.coupon_code,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _advance_status(db: Session, order: Order) -> None:
    """Demo realism: move status forward based on elapsed time. Never moves an
    order backwards and never touches cancelled/delivered orders."""
    if not get_settings().simulate_order_progress:
        return
    if order.order_status not in STATUS_SEQUENCE or order.order_status == OrderStatus.DELIVERED:
        return
    elapsed = (datetime.now(timezone.utc) - _aware(order.created_at)).total_seconds() / 60
    prep_done_at = max(order.estimated_delivery_minutes - get_settings().delivery_buffer_minutes, 5)
    if elapsed >= order.estimated_delivery_minutes:
        target = OrderStatus.DELIVERED
    elif elapsed >= prep_done_at:
        target = OrderStatus.OUT_FOR_DELIVERY
    elif elapsed >= 2:
        target = OrderStatus.PREPARING
    else:
        target = OrderStatus.CONFIRMED
    if STATUS_SEQUENCE.index(target) > STATUS_SEQUENCE.index(order.order_status):
        order.order_status = target
        db.commit()


def order_dict(order: Order, include_items: bool = True) -> dict:
    created = _aware(order.created_at)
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
        "estimated_delivery_at": (created + timedelta(minutes=order.estimated_delivery_minutes)).isoformat(),
        "cancellable": order.order_status in OrderStatus.CANCELLABLE,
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
            }
            for it in order.items
        ]
    return data


def _load_order(db: Session, order_id: str) -> Order:
    order_id = (order_id or "").strip().upper()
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
    bill = billing_service.calculate_bill(db, session)
    fingerprint = _fingerprint(db, session)
    token = session_service.set_pending(
        session, "place_order", fingerprint, {"total_amount": bill["total_amount"]}
    )
    db.commit()
    return {
        "ok": True,
        "status": "awaiting_confirmation",
        "confirmation_token": token,
        "bill": bill,
        "delivery_details": details,
        "message": "Read the bill and delivery details to the customer and ask them to confirm.",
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

    settings = get_settings()
    max_prep = max(line.menu_item.preparation_time for line in lines)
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
        order_status=OrderStatus.CONFIRMED,
        delivery_name=details["name"],
        delivery_phone=details["phone"],
        delivery_address=details["address"],
        delivery_landmark=details.get("landmark"),
        delivery_instructions=details.get("instructions"),
        estimated_delivery_minutes=max_prep + settings.delivery_buffer_minutes,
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
            )
        )
    db.add(order)
    cart_service.empty_cart(db, session)
    session_service.clear_pending(session)
    session.coupon_code = None
    session.last_order_id = order.order_id
    session.last_confirmation_token = confirmation_token
    db.commit()
    return {"ok": True, "order": order_dict(order), "message": "Order placed successfully."}


# ---------------------------------------------------------------- tracking
def track_order(db: Session, session: AgentSession, order_id: str | None = None, phone: str | None = None) -> dict:
    if order_id:
        order = _load_order(db, order_id)
        if not _owns(session, order, phone):
            raise NotFoundError(
                "No order with that id was found for you. Provide the phone number used for the order.",
                code="order_not_found",
            )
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
    order.order_status = OrderStatus.CANCELLED
    session_service.clear_pending(session)
    db.commit()
    return {"ok": True, "order": order_dict(order), "message": "Order cancelled."}


# ---------------------------------------------------------------- admin
def update_status(db: Session, order_id: str, status: str) -> dict:
    match = next((s for s in OrderStatus.ALL if s.lower() == (status or "").strip().lower()), None)
    if match is None:
        raise ValidationError(f"Status must be one of: {', '.join(OrderStatus.ALL)}.", code="invalid_status")
    order = _load_order(db, order_id)
    order.order_status = match
    db.commit()
    return {"ok": True, "order": order_dict(order)}
