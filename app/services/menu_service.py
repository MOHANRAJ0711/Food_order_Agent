"""Menu queries: listing, natural-language search, availability and details."""
from __future__ import annotations

import re
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.models import Category, MenuItem
from app.services.errors import NotFoundError, ValidationError
from app.services.formatting import menu_item_dict

STOP_WORDS = {
    "a", "an", "the", "some", "any", "do", "you", "have", "what", "which", "is", "are", "there",
    "available", "i", "want", "would", "like", "to", "order", "get", "me", "please", "show",
    "dishes", "dish", "items", "item", "food", "foods", "options", "option", "something", "with",
    "and", "or", "of", "in", "on", "for", "your", "menu", "can", "could", "give", "list", "all",
    "one", "two", "three", "four", "five", "add", "my", "cart",
}
VEG_WORDS = {"veg", "vegetarian", "veggie"}
NONVEG_HINTS = {"non", "nonveg", "non-veg"}


def _normalise(token: str) -> str:
    token = token.lower()
    for suffix in ("ies", "es", "s"):
        if len(token) > 4 and token.endswith(suffix):
            if suffix == "ies":
                return token[:-3] + "y"
            return token[: -len(suffix)]
    return token


def _tokens(text: str) -> list[str]:
    return [_normalise(t) for t in re.findall(r"[a-zA-Z0-9]+", text or "")]


def _all_items(db: Session, include_unavailable: bool = True) -> list[MenuItem]:
    stmt = select(MenuItem).options(joinedload(MenuItem.category)).join(Category)
    if not include_unavailable:
        stmt = stmt.where(MenuItem.availability.is_(True))
    return list(db.scalars(stmt.order_by(Category.sort_order, MenuItem.food_name)).unique())


def get_item(db: Session, food_id: int) -> MenuItem:
    try:
        food_id = int(food_id)
    except (TypeError, ValueError):
        raise ValidationError("food_id must be an integer.", code="invalid_food_id")
    item = db.get(MenuItem, food_id, options=[joinedload(MenuItem.category)])
    if item is None:
        raise NotFoundError(f"No menu item with id {food_id}.", code="food_not_found", food_id=food_id)
    return item


def get_menu(db: Session, include_unavailable: bool = False) -> dict:
    grouped: dict[str, list[dict]] = {}
    for item in _all_items(db, include_unavailable=include_unavailable):
        grouped.setdefault(item.category.category_name, []).append(menu_item_dict(item))
    return {
        "ok": True,
        "categories": [{"category": name, "items": items} for name, items in grouped.items()],
        "item_count": sum(len(v) for v in grouped.values()),
    }


def _score(item: MenuItem, query_tokens: list[str], raw_query: str) -> float:
    name_tokens = set(_tokens(item.food_name))
    tag_tokens = set(_tokens(item.tags))
    cat_tokens = set(_tokens(item.category.category_name))
    desc_tokens = set(_tokens(item.description))

    score = 0.0
    for tok in query_tokens:
        if tok in name_tokens:
            score += 3
        elif tok in tag_tokens:
            score += 2.5
        elif tok in cat_tokens:
            score += 2
        elif tok in desc_tokens:
            score += 0.75
        else:
            # tolerate small typos / partial words ("biriyani", "panner")
            best = max(
                (SequenceMatcher(None, tok, cand).ratio() for cand in name_tokens | tag_tokens),
                default=0,
            )
            if best >= 0.8 and len(tok) >= 4:
                score += 2 * best
    raw = raw_query.lower().strip()
    if raw and raw == item.food_name.lower():
        score += 10
    elif raw and raw in item.food_name.lower():
        score += 3
    return score


def search_menu(
    db: Session,
    query: str,
    food_type: str | None = None,
    max_price: float | None = None,
    include_unavailable: bool = False,
    limit: int = 10,
) -> dict:
    query = (query or "").strip()
    if len(query) > 200:
        raise ValidationError("Search query is too long.", code="query_too_long")

    raw_tokens = _tokens(query)
    # Infer veg / non-veg filter from words in the query when not explicit.
    if food_type is None:
        lowered = query.lower()
        if re.search(r"\bnon[\s-]?veg", lowered):
            food_type = "non-veg"
        elif any(t in VEG_WORDS for t in raw_tokens):
            food_type = "veg"
    if food_type is not None:
        food_type = food_type.lower().replace("_", "-").replace(" ", "-")
        if food_type in {"vegetarian", "veggie"}:
            food_type = "veg"
        if food_type in {"nonveg", "non-vegetarian"}:
            food_type = "non-veg"
        if food_type not in {"veg", "non-veg"}:
            raise ValidationError("food_type must be 'veg' or 'non-veg'.", code="invalid_food_type")

    query_tokens = [t for t in raw_tokens if t not in STOP_WORDS and t not in VEG_WORDS | NONVEG_HINTS]

    candidates = _all_items(db, include_unavailable=True)
    results: list[tuple[float, MenuItem]] = []
    for item in candidates:
        if food_type and item.food_type != food_type:
            continue
        if max_price is not None and float(item.price) > float(max_price):
            continue
        score = _score(item, query_tokens, query) if query_tokens else 1.0
        if score > 0:
            results.append((score, item))

    results.sort(key=lambda pair: (-pair[0], pair[1].food_name))
    # Keep only reasonably strong matches relative to the best one.
    if results and query_tokens:
        top = results[0][0]
        results = [r for r in results if r[0] >= max(1.0, top * 0.4)]

    available = [menu_item_dict(i, detailed=True) for _, i in results if i.availability][:limit]
    unavailable = [i.food_name for _, i in results if not i.availability]

    response: dict = {"ok": True, "query": query, "results": available, "count": len(available)}
    if unavailable:
        response["matching_but_unavailable"] = unavailable[:5]
    if include_unavailable:
        response["results"] = [menu_item_dict(i, detailed=True) for _, i in results][:limit]
        response["count"] = len(response["results"])
    if not response["results"]:
        response["message"] = "No matching available items found."
        response["available_categories"] = [
            c.category_name for c in db.scalars(select(Category).order_by(Category.sort_order))
        ]
    return response


def resolve_food(db: Session, food_id: int | None = None, food_name: str | None = None) -> MenuItem:
    """Find exactly one menu item by id or by (unambiguous) name."""
    if food_id not in (None, "", 0):
        return get_item(db, food_id)
    if not food_name or not food_name.strip():
        raise ValidationError("Provide food_id or food_name.", code="missing_food_reference")

    name = food_name.strip().lower()
    items = _all_items(db, include_unavailable=True)
    exact = [i for i in items if i.food_name.lower() == name]
    if exact:
        return exact[0]

    found = search_menu(db, food_name, include_unavailable=True, limit=5)["results"]
    if not found:
        raise NotFoundError(
            f"'{food_name}' is not on our menu.", code="food_not_found", requested=food_name
        )
    if len(found) == 1:
        return get_item(db, found[0]["food_id"])
    raise ValidationError(
        f"'{food_name}' matches several dishes. Ask the customer which one they mean.",
        code="ambiguous_food_name",
        requested=food_name,
        candidates=[{"food_id": f["food_id"], "food_name": f["food_name"], "price": f["price"]} for f in found],
    )


def check_availability(db: Session, food_id: int) -> dict:
    item = get_item(db, food_id)
    return {
        "ok": True,
        "food_id": item.food_id,
        "food_name": item.food_name,
        "available": bool(item.availability),
        "preparation_time_minutes": item.preparation_time,
        "note": "Minutes per batch. Ask estimate_time for a real delivery time.",
    }


def get_food_details(db: Session, food_id: int, branch_id: int | None = None) -> dict:
    item = get_item(db, food_id)
    data = menu_item_dict(item, detailed=True)
    data["kitchen"] = {
        "minutes_per_batch": item.preparation_time,
        "portions_per_batch": item.batch_size,
        "batches_at_once": item.stations,
        "daily_capacity": item.daily_capacity,
        "advance_portions_per_day_of_notice": item.advance_portions_per_day,
    }
    if branch_id:
        from app.services import kitchen_service  # local import: kitchen_service imports models only

        today = kitchen_service.to_local(kitchen_service.current_time()).date()
        data["kitchen"]["remaining_today"] = kitchen_service.remaining_on(db, branch_id, item, today)
    return {"ok": True, "item": data}


def set_availability(db: Session, food_id: int, available: bool) -> dict:
    item = get_item(db, food_id)
    item.availability = bool(available)
    db.commit()
    return {"ok": True, "item": menu_item_dict(item, detailed=True)}


# Shown when there isn't enough order history yet to know what sells.
CHEF_PICKS = ["Chicken Biryani", "Butter Chicken", "Paneer Butter Masala", "Chicken 65", "Veg Biryani",
              "Garlic Naan", "Mango Lassi", "Gulab Jamun"]


def recommendations(db: Session, food_type: str | None = None, category: str | None = None, limit: int = 4) -> dict:
    """Best sellers from the last 30 days of real orders, topped up with the chef's picks.
    Only currently available dishes are ever suggested."""
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import func

    from app.models import Order, OrderItem, OrderStatus

    since = datetime.now(timezone.utc) - timedelta(days=30)
    sold = dict(db.execute(
        select(OrderItem.food_id, func.sum(OrderItem.quantity))
        .join(Order, Order.order_id == OrderItem.order_id)
        .where(Order.created_at >= since, Order.order_status != OrderStatus.CANCELLED)
        .group_by(OrderItem.food_id)
    ).all())
    items = _all_items(db, include_unavailable=False)
    if food_type:
        items = [i for i in items if i.food_type == food_type.lower().replace(" ", "-")]
    if category:
        items = [i for i in items if category.lower() in i.category.category_name.lower()]
    picks = {name: rank for rank, name in enumerate(CHEF_PICKS)}
    ranked = sorted(items, key=lambda i: (-(sold.get(i.food_id) or 0), picks.get(i.food_name, 99), i.food_name))
    chosen = ranked[:limit]
    return {
        "ok": True,
        "recommendations": [{**menu_item_dict(i), "why": "popular with our customers" if sold.get(i.food_id)
                             else "chef's pick"} for i in chosen],
        "message": "Suggest one or two of these, naturally. Never suggest a dish that isn't in this list.",
    }
