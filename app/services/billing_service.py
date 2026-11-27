"""Bill calculation. All amounts derive from DB prices + the business rules
below / in config. The LLM never supplies any amount."""
from __future__ import annotations

from decimal import Decimal

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AgentSession
from app.services import cart_service
from app.services.formatting import money, money_out

# Coupon rules (business configuration). Keys are upper-case codes.
COUPONS: dict[str, dict] = {
    "WELCOME10": {
        "type": "percent", "value": Decimal("10"), "max_discount": Decimal("100"),
        "min_subtotal": Decimal("300"), "description": "10% off (up to 100) on orders of 300 or more",
    },
    "FLAT50": {
        "type": "flat", "value": Decimal("50"), "min_subtotal": Decimal("600"),
        "description": "Flat 50 off on orders of 600 or more",
    },
    "FREEDEL": {
        "type": "free_delivery", "min_subtotal": Decimal("200"),
        "description": "Free delivery on orders of 200 or more",
    },
}


def _evaluate_coupon(code: str, subtotal: Decimal, delivery: Decimal) -> tuple[Decimal, Decimal, str | None]:
    """Return (discount, delivery_after, reason_not_applied)."""
    rule = COUPONS.get(code)
    if rule is None:
        return money(0), delivery, "invalid"
    if subtotal < rule["min_subtotal"]:
        return money(0), delivery, f"requires a subtotal of at least {money_out(rule['min_subtotal'])}"
    if rule["type"] == "percent":
        discount = min(subtotal * rule["value"] / 100, rule.get("max_discount", subtotal))
        return money(discount), delivery, None
    if rule["type"] == "flat":
        return money(min(rule["value"], subtotal)), delivery, None
    if rule["type"] == "free_delivery":
        return money(0), money(0), None
    return money(0), delivery, "invalid"


def calculate_bill(
    db: Session,
    session: AgentSession,
    coupon_code: str | None = None,
    remove_coupon: bool = False,
) -> dict:
    settings = get_settings()
    notes: list[str] = []

    if remove_coupon:
        session.coupon_code = None
        notes.append("Coupon removed.")
    if coupon_code:
        code = coupon_code.strip().upper()
        if code in COUPONS:
            session.coupon_code = code
        else:
            notes.append(f"Coupon '{coupon_code}' is not valid.")
    if remove_coupon or coupon_code:
        # Only commit when something changed: an unconditional commit here released the
        # row locks place_order holds, letting parallel submissions of one token through.
        db.commit()

    lines = cart_service.cart_lines(db, session)
    if not lines:
        return {"ok": True, "is_empty": True, "message": "The cart is empty.", "notes": notes}

    items, subtotal, unavailable = [], money(0), []
    for line in lines:
        menu = line.menu_item
        unit = money(menu.price)
        total = unit * line.quantity
        subtotal += total
        if not menu.availability:
            unavailable.append(menu.food_name)
        items.append(
            {
                "food_id": menu.food_id,
                "food_name": menu.food_name,
                "quantity": line.quantity,
                "unit_price": money_out(unit),
                "total_price": money_out(total),
                **({"note": line.note} if line.note else {}),
            }
        )

    takeaway = session.fulfilment == "pickup"
    if takeaway:
        delivery = money(0)
        notes.append("Takeaway: no delivery charge.")
    else:
        delivery = money(0) if subtotal >= settings.free_delivery_threshold else money(settings.delivery_charge)
        if delivery == 0:
            notes.append(f"Free delivery on orders of {money_out(settings.free_delivery_threshold)} or more.")

    discount = money(0)
    applied_coupon = None
    if session.coupon_code:
        discount, delivery_after, reason = _evaluate_coupon(session.coupon_code, subtotal, delivery)
        if reason:
            notes.append(f"Coupon {session.coupon_code} not applied: {reason}.")
        else:
            applied_coupon = session.coupon_code
            if delivery_after != delivery:
                notes.append("Coupon waived the delivery charge.")
            delivery = delivery_after

    taxable = subtotal - discount
    tax = money(taxable * settings.tax_rate)
    total = money(taxable + tax + delivery)

    bill = {
        "ok": True,
        "is_empty": False,
        "currency": settings.currency_symbol,
        "items": items,
        "subtotal": money_out(subtotal),
        "discount": money_out(discount),
        "coupon_code": applied_coupon,
        "tax_rate_percent": float(settings.tax_rate * 100),
        "tax": money_out(tax),
        "delivery_charge": money_out(delivery),
        "total_amount": money_out(total),
        "order_type": "takeaway" if takeaway else "delivery",
        "notes": notes,
    }
    if unavailable:
        bill["warning"] = f"Unavailable items in cart: {', '.join(unavailable)}"
        bill["unavailable_items"] = unavailable
    return bill


def list_coupons() -> list[dict]:
    return [{"code": code, "description": rule["description"]} for code, rule in COUPONS.items()]
