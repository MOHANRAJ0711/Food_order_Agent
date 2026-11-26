"""Seed the menu with sample data. Run directly: `python -m app.seed`."""
from __future__ import annotations

from decimal import Decimal
from urllib.parse import quote_plus

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Category, MenuItem

CATEGORIES = ["Starters", "Biryani", "Main Course", "Breads", "Chinese", "Desserts", "Beverages"]

# name, category, price, veg/non-veg, prep minutes, available, description, tags
MENU = [
    ("Chicken 65", "Starters", 220, "non-veg", 15, True, "Spicy deep-fried chicken bites tossed with curry leaves.", "spicy, fried, chicken fry"),
    ("Chicken Tikka", "Starters", 260, "non-veg", 20, True, "Boneless chicken marinated in yogurt and spices, grilled in tandoor.", "grilled, tandoori, kebab"),
    ("Paneer Tikka", "Starters", 240, "veg", 18, True, "Cottage cheese cubes marinated and grilled with peppers and onions.", "grilled, tandoori, cottage cheese"),
    ("Gobi Manchurian", "Starters", 180, "veg", 15, True, "Crispy cauliflower florets in a tangy Indo-Chinese sauce.", "cauliflower, crispy"),
    ("Fish Fry", "Starters", 300, "non-veg", 20, False, "Coastal-style masala fried seer fish.", "seafood, fried, spicy"),
    ("Chicken Biryani", "Biryani", 280, "non-veg", 25, True, "Fragrant basmati rice layered with spiced chicken, slow-cooked dum style.", "chicken rice, dum biryani"),
    ("Mutton Biryani", "Biryani", 360, "non-veg", 30, True, "Tender mutton pieces cooked with aromatic basmati rice.", "lamb, goat, mutton rice"),
    ("Egg Biryani", "Biryani", 220, "non-veg", 20, True, "Basmati rice cooked with masala boiled eggs.", "egg rice"),
    ("Veg Biryani", "Biryani", 210, "veg", 20, True, "Basmati rice cooked with seasonal vegetables and whole spices.", "vegetable biryani, veg rice"),
    ("Paneer Biryani", "Biryani", 250, "veg", 22, True, "Basmati rice layered with spiced paneer cubes.", "cottage cheese rice"),
    ("Butter Chicken", "Main Course", 320, "non-veg", 20, True, "Tandoori chicken simmered in a creamy tomato-butter gravy. Mild.", "murgh makhani, creamy, mild, chicken curry"),
    ("Chicken Chettinad", "Main Course", 310, "non-veg", 22, True, "Fiery South Indian chicken curry with roasted spices.", "spicy, chicken curry"),
    ("Mutton Rogan Josh", "Main Course", 380, "non-veg", 30, True, "Kashmiri-style slow-cooked mutton curry.", "lamb curry, mutton curry"),
    ("Paneer Butter Masala", "Main Course", 270, "veg", 18, True, "Paneer cubes in a rich, creamy tomato gravy.", "creamy, mild, paneer curry"),
    ("Dal Makhani", "Main Course", 220, "veg", 15, True, "Black lentils slow-cooked overnight with butter and cream.", "lentils, dal, daal"),
    ("Kadai Vegetable", "Main Course", 230, "veg", 18, True, "Mixed vegetables cooked with bell peppers in kadai masala.", "mixed veg, spicy"),
    ("Butter Naan", "Breads", 50, "veg", 8, True, "Soft leavened bread brushed with butter.", "naan, bread"),
    ("Garlic Naan", "Breads", 60, "veg", 8, True, "Naan topped with garlic and coriander.", "naan, bread"),
    ("Tandoori Roti", "Breads", 30, "veg", 6, True, "Whole-wheat bread baked in the tandoor.", "roti, chapati, bread"),
    ("Laccha Paratha", "Breads", 55, "veg", 8, True, "Flaky layered whole-wheat paratha.", "paratha, bread"),
    ("Chicken Fried Rice", "Chinese", 230, "non-veg", 15, True, "Wok-tossed rice with chicken, egg and vegetables.", "fried rice, chicken rice"),
    ("Veg Fried Rice", "Chinese", 190, "veg", 12, True, "Wok-tossed rice with fresh vegetables.", "fried rice"),
    ("Chicken Hakka Noodles", "Chinese", 240, "non-veg", 15, True, "Stir-fried noodles with chicken and vegetables.", "noodles, chowmein"),
    ("Veg Hakka Noodles", "Chinese", 200, "veg", 12, True, "Stir-fried noodles with crunchy vegetables.", "noodles, chowmein"),
    ("Gulab Jamun", "Desserts", 90, "veg", 5, True, "Two warm milk dumplings soaked in rose-cardamom syrup.", "sweet, dessert"),
    ("Rasmalai", "Desserts", 120, "veg", 5, True, "Soft cottage-cheese patties in saffron milk.", "sweet, dessert"),
    ("Chocolate Brownie", "Desserts", 140, "veg", 5, False, "Warm fudgy brownie.", "sweet, chocolate, dessert"),
    ("Coca-Cola", "Beverages", 60, "veg", 1, True, "Chilled Coca-Cola, 300 ml can.", "coke, cola, soft drink, soda, cold drink"),
    ("Sprite", "Beverages", 60, "veg", 1, True, "Chilled Sprite, 300 ml can.", "lemon soda, soft drink, soda, cold drink"),
    ("Mango Lassi", "Beverages", 110, "veg", 5, True, "Thick yogurt smoothie blended with Alphonso mango.", "lassi, yogurt drink, sweet"),
    ("Sweet Lassi", "Beverages", 90, "veg", 5, True, "Classic sweetened yogurt drink.", "lassi, yogurt drink, sweet"),
    ("Masala Chaas", "Beverages", 60, "veg", 3, True, "Spiced buttermilk with mint and cumin.", "buttermilk, chaas"),
    ("Mineral Water", "Beverages", 30, "veg", 1, True, "1 litre packaged drinking water.", "water, bottle"),
]


def seed_menu(db: Session, force: bool = False) -> int:
    """Insert categories and menu items if the menu is empty. Returns rows inserted."""
    if not force and db.scalar(select(func.count(MenuItem.food_id))):
        return 0

    cats: dict[str, Category] = {c.category_name: c for c in db.scalars(select(Category))}
    for idx, name in enumerate(CATEGORIES):
        if name not in cats:
            cats[name] = Category(category_name=name, sort_order=idx)
            db.add(cats[name])
    db.flush()

    existing = {m.food_name for m in db.scalars(select(MenuItem))}
    inserted = 0
    for name, cat, price, ftype, prep, avail, desc, tags in MENU:
        if name in existing:
            continue
        db.add(
            MenuItem(
                food_name=name,
                description=desc,
                category_id=cats[cat].category_id,
                price=Decimal(price),
                availability=avail,
                preparation_time=prep,
                food_type=ftype,
                image_url=f"https://placehold.co/400x300?text={quote_plus(name)}",
                tags=tags,
            )
        )
        inserted += 1
    db.commit()
    return inserted


if __name__ == "__main__":
    from app.database import SessionLocal, init_db

    init_db()
    with SessionLocal() as session:
        print(f"Inserted {seed_menu(session)} menu items.")
