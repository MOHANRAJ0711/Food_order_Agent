"""Serialisation helpers shared by services (Decimal-safe, JSON friendly)."""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from app.models import MenuItem

TWO_PLACES = Decimal("0.01")


def money(value: Decimal | int | float) -> Decimal:
    return Decimal(value).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def money_out(value: Decimal) -> float:
    """Decimal -> float for JSON (already rounded to 2dp)."""
    return float(money(value))


def menu_item_dict(item: MenuItem, detailed: bool = False) -> dict:
    data = {
        "food_id": item.food_id,
        "food_name": item.food_name,
        "category": item.category.category_name if item.category else None,
        "price": money_out(item.price),
        "food_type": item.food_type,
        "available": bool(item.availability),
    }
    if detailed:
        data.update(
            description=item.description,
            preparation_time_minutes=item.preparation_time,
            image_url=item.image_url,
        )
    return data
