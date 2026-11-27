"""Session-scoped shopping cart. Prices are never stored in the cart; they are
always read from the menu at view / bill / order time."""
from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, joinedload

from app.config import get_settings
from app.models import AgentSession, Cart, CartItem, MenuItem
from app.services import kitchen_service, menu_service
from app.services.errors import NotFoundError, ValidationError
from app.services.formatting import money, money_out


def get_or_create_cart(db: Session, session: AgentSession) -> Cart:
    cart = db.scalar(
        select(Cart)
        .where(Cart.session_id == session.session_id)
        .options(joinedload(Cart.items).joinedload(CartItem.menu_item).joinedload(MenuItem.category))
    )
    if cart is None:
        cart = Cart(session_id=session.session_id, customer_id=session.customer_id)
        db.add(cart)
        db.flush()
    elif session.customer_id and cart.customer_id != session.customer_id:
        cart.customer_id = session.customer_id
    return cart


def _validate_quantity(quantity, allow_zero: bool = False) -> int:
    settings = get_settings()
    try:
        qty = int(quantity)
        if float(quantity) != qty:
            raise ValueError
    except (TypeError, ValueError):
        raise ValidationError("Quantity must be a whole number.", code="invalid_quantity")
    minimum = 0 if allow_zero else 1
    if qty < minimum:
        raise ValidationError(f"Quantity must be at least {minimum}.", code="invalid_quantity")
    if qty > settings.max_quantity_per_item:
        raise ValidationError(
            f"Maximum {settings.max_quantity_per_item} of one item per order. For more, please contact the "
            "restaurant directly.",
            code="quantity_limit_exceeded",
            max_quantity=settings.max_quantity_per_item,
        )
    return qty


def _clean_note(note) -> str | None:
    """Customisation text for the kitchen ("less spicy, no onion"). Empty / 'none' clears it."""
    if note is None:
        return None
    text = " ".join(str(note).split())
    if text.lower() in {"", "none", "no", "nothing", "remove", "clear"}:
        return ""
    if len(text) > 150:
        raise ValidationError("That note is too long; keep it under 150 characters.", code="note_too_long")
    return text


def _find_line(cart: Cart, food_id: int) -> CartItem | None:
    return next((line for line in cart.items if line.food_id == food_id), None)


def view_cart(db: Session, session: AgentSession) -> dict:
    cart = get_or_create_cart(db, session)
    lines, subtotal, unavailable = [], money(0), []
    for line in cart.items:
        item = line.menu_item
        line_total = money(item.price) * line.quantity
        subtotal += line_total
        if not item.availability:
            unavailable.append(item.food_name)
        lines.append(
            {
                "food_id": item.food_id,
                "food_name": item.food_name,
                "quantity": line.quantity,
                "unit_price": money_out(item.price),
                "line_total": money_out(line_total),
                "available": bool(item.availability),
                "food_type": item.food_type,
                **({"note": line.note} if line.note else {}),
            }
        )
    result = {
        "ok": True,
        "items": lines,
        "item_count": sum(line["quantity"] for line in lines),
        "subtotal": money_out(subtotal),
        "is_empty": not lines,
    }
    if unavailable:
        result["warning"] = f"Currently unavailable and must be removed before ordering: {', '.join(unavailable)}"
    return result


def add_to_cart(
    db: Session,
    session: AgentSession,
    quantity: int = 1,
    food_id: int | None = None,
    food_name: str | None = None,
    note: str | None = None,
) -> dict:
    settings = get_settings()
    qty = _validate_quantity(quantity)
    note = _clean_note(note)
    item = menu_service.resolve_food(db, food_id=food_id, food_name=food_name)
    if not item.availability:
        alternatives = menu_service.search_menu(db, item.category.category_name, limit=4)["results"]
        raise ValidationError(
            f"{item.food_name} is currently unavailable.",
            code="item_unavailable",
            food_id=item.food_id,
            alternatives=[{"food_id": a["food_id"], "food_name": a["food_name"], "price": a["price"]} for a in alternatives],
        )

    cart = get_or_create_cart(db, session)
    line = _find_line(cart, item.food_id)
    if line:  # duplicate add -> increase quantity
        new_qty = line.quantity + qty
        if new_qty > settings.max_quantity_per_item:
            raise ValidationError(
                f"That would make {new_qty} x {item.food_name}; the maximum is {settings.max_quantity_per_item}.",
                code="quantity_limit_exceeded",
                current_quantity=line.quantity,
            )
        line.quantity = new_qty
        if note is not None:
            line.note = note or None
        action = "increased"
    else:
        if len(cart.items) >= settings.max_distinct_items:
            raise ValidationError("Cart has too many different items.", code="cart_full")
        line = CartItem(food_id=item.food_id, quantity=qty, menu_item=item, note=note or None)
        cart.items.append(line)
        action = "added"
    db.commit()
    result = {
        "ok": True,
        "action": action,
        "food_id": item.food_id,
        "food_name": item.food_name,
        "added_quantity": qty,
        "quantity_in_cart": line.quantity,
        "unit_price": money_out(item.price),
        "note": line.note,
        "cart": view_cart(db, session),
    }
    note = kitchen_service.capacity_note(db, session.branch_id, item, line.quantity)
    if note:
        result["capacity_note"] = note
    return result


def _resolve_cart_line(db: Session, cart: Cart, food_id, food_name) -> CartItem:
    if food_id not in (None, "", 0):
        try:
            fid = int(food_id)
        except (TypeError, ValueError):
            raise ValidationError("food_id must be an integer.", code="invalid_food_id")
        line = _find_line(cart, fid)
        if line is None:
            raise NotFoundError("That item is not in the cart.", code="not_in_cart", food_id=fid)
        return line
    if not food_name:
        raise ValidationError("Provide food_id or food_name.", code="missing_food_reference")
    # Match against cart contents first ("the biryani" -> the only biryani in cart).
    tokens = set(menu_service._tokens(food_name)) - menu_service.STOP_WORDS
    matches = [
        line for line in cart.items
        if food_name.strip().lower() == line.menu_item.food_name.lower()
        or (tokens and tokens <= set(menu_service._tokens(line.menu_item.food_name + " " + line.menu_item.tags)))
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise ValidationError(
            f"More than one item in the cart matches '{food_name}'. Ask which one.",
            code="ambiguous_food_name",
            candidates=[{"food_id": m.food_id, "food_name": m.menu_item.food_name, "quantity": m.quantity} for m in matches],
        )
    raise NotFoundError(f"'{food_name}' is not in the cart.", code="not_in_cart")


def set_note(db: Session, session: AgentSession, note: str, food_id: int | None = None,
             food_name: str | None = None) -> dict:
    """Add / change / clear the customisation of a dish already in the cart."""
    cleaned = _clean_note(note if note is not None else "")
    cart = get_or_create_cart(db, session)
    line = _resolve_cart_line(db, cart, food_id, food_name)
    line.note = cleaned or None
    db.commit()
    return {"ok": True, "action": "note_saved" if line.note else "note_cleared",
            "food_name": line.menu_item.food_name, "note": line.note, "cart": view_cart(db, session)}


def update_cart(
    db: Session, session: AgentSession, quantity: int, food_id: int | None = None, food_name: str | None = None,
    note: str | None = None,
) -> dict:
    qty = _validate_quantity(quantity, allow_zero=True)
    note = _clean_note(note)
    cart = get_or_create_cart(db, session)
    line = _resolve_cart_line(db, cart, food_id, food_name)
    name, old = line.menu_item.food_name, line.quantity
    if qty == 0:
        cart.items.remove(line)
        db.commit()
        return {"ok": True, "action": "removed", "food_name": name, "cart": view_cart(db, session)}
    line.quantity = qty
    if note is not None:
        line.note = note or None
    db.commit()
    result = {
        "ok": True,
        "action": "updated",
        "food_name": name,
        "previous_quantity": old,
        "new_quantity": qty,
        "cart": view_cart(db, session),
    }
    note = kitchen_service.capacity_note(db, session.branch_id, line.menu_item, qty)
    if note:
        result["capacity_note"] = note
    return result


def remove_from_cart(db: Session, session: AgentSession, food_id: int | None = None, food_name: str | None = None) -> dict:
    cart = get_or_create_cart(db, session)
    line = _resolve_cart_line(db, cart, food_id, food_name)
    name = line.menu_item.food_name
    cart.items.remove(line)
    db.commit()
    return {"ok": True, "action": "removed", "food_name": name, "cart": view_cart(db, session)}


def empty_cart(db: Session, session: AgentSession) -> None:
    """Delete all lines of the session cart (caller commits)."""
    cart = get_or_create_cart(db, session)
    db.execute(delete(CartItem).where(CartItem.cart_id == cart.cart_id))
    db.expire(cart, ["items"])


def clear_cart(db: Session, session: AgentSession) -> dict:
    empty_cart(db, session)
    db.commit()
    return {"ok": True, "action": "cleared", "cart": view_cart(db, session)}


def cart_lines(db: Session, session: AgentSession) -> list[CartItem]:
    return list(get_or_create_cart(db, session).items)
