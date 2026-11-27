"""Seed the menu with sample data. Run directly: `python -m app.seed`."""
from __future__ import annotations

from decimal import Decimal
from urllib.parse import quote_plus

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Branch, Category, Locality, MenuItem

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


# Kitchen capacity per category: (minutes per batch, portions per batch, stations,
# daily capacity, advance portions per day of notice, max portions on any one day)
CATEGORY_CAPACITY = {
    "Biryani": (25, 40, 2, 300, 100, 2000),
    "Starters": (15, 10, 2, 200, 80, 1000),
    "Main Course": (20, 20, 2, 200, 80, 1000),
    "Breads": (8, 12, 1, 600, 200, 2000),
    "Chinese": (12, 4, 2, 250, 60, 800),
    "Desserts": (5, 50, 1, 150, 100, 1500),
    "Beverages": (1, 100, 1, 1000, 500, 5000),
}
# Per-dish overrides of the category defaults.
DISH_CAPACITY = {
    "Mutton Biryani": (30, 30, 2, 200, 80, 1500),
    "Mutton Rogan Josh": (30, 20, 2, 150, 60, 800),
}

# name, city, address, lat, lng
BRANCHES = [
    ("Spice Route - T. Nagar", "Chennai", "Usman Road, T. Nagar, Chennai 600017", 13.0418, 80.2341),
    ("Spice Route - Gandhipuram", "Coimbatore", "Cross Cut Road, Gandhipuram, Coimbatore 641012", 11.0168, 76.9558),
    ("Spice Route - Five Roads", "Salem", "Omalur Main Road, Five Roads, Salem 636004", 11.6643, 78.1460),
]

# name, aliases, pincode, city, lat, lng. Sample data; a few are deliberately beyond 50 km.
LOCALITIES = [
    # Chennai (branch: T. Nagar)
    ("T. Nagar", "t nagar, thyagaraya nagar, tnagar, pondy bazaar", "600017", "Chennai", 13.0418, 80.2341),
    ("Adyar", "adayar, besant nagar", "600020", "Chennai", 13.0012, 80.2565),
    ("Anna Nagar", "annanagar", "600040", "Chennai", 13.0850, 80.2101),
    ("Velachery", "velacheri", "600042", "Chennai", 12.9815, 80.2180),
    ("Porur", "", "600116", "Chennai", 13.0382, 80.1565),
    ("Ambattur", "", "600053", "Chennai", 13.1143, 80.1548),
    ("Sholinganallur", "omr", "600119", "Chennai", 12.9010, 80.2279),
    ("Avadi", "", "600054", "Chennai", 13.1067, 80.0970),
    ("Tambaram", "thambaram, east tambaram, west tambaram", "600045", "Chennai", 12.9249, 80.1000),
    ("Guduvanchery", "guduvancheri", "603202", "Chennai", 12.8448, 80.0610),
    ("Sriperumbudur", "sriperambadur", "602105", "Chennai", 12.9675, 79.9419),
    ("Ponneri", "", "601204", "Chennai", 13.3380, 80.1940),
    ("Tiruvallur", "thiruvallur", "602001", "Chennai", 13.1431, 79.9086),
    ("Chengalpattu", "chengalpet", "603001", "Chennai", 12.6919, 79.9766),
    ("Kanchipuram", "kanchi, kancheepuram", "631501", "Chennai", 12.8342, 79.7036),
    ("Arakkonam", "arakonam", "631001", "Chennai", 13.0845, 79.6710),
    # Coimbatore (branch: Gandhipuram)
    ("Gandhipuram", "gandhi puram", "641012", "Coimbatore", 11.0168, 76.9558),
    ("RS Puram", "r s puram, rspuram", "641002", "Coimbatore", 11.0089, 76.9500),
    ("Ukkadam", "", "641001", "Coimbatore", 10.9890, 76.9610),
    ("Perur", "", "641010", "Coimbatore", 10.9750, 76.9130),
    ("Peelamedu", "", "641004", "Coimbatore", 11.0300, 77.0200),
    ("Thudiyalur", "", "641034", "Coimbatore", 11.0800, 76.9420),
    ("Singanallur", "", "641005", "Coimbatore", 10.9990, 77.0300),
    ("Saravanampatti", "saravanampatty", "641035", "Coimbatore", 11.0790, 77.0020),
    ("Kovaipudur", "kovai pudur", "641042", "Coimbatore", 10.9420, 76.9300),
    ("Ganapathy", "ganapathy pudur, ganapathi", "641006", "Coimbatore", 11.0410, 76.9810),
    ("Mettupalayam", "", "641301", "Coimbatore", 11.2990, 76.9346),
    ("Avinashi", "avanashi", "641654", "Coimbatore", 11.1929, 77.2690),
    ("Pollachi", "", "642001", "Coimbatore", 10.6590, 77.0080),
    ("Tiruppur", "tirupur", "641601", "Coimbatore", 11.1085, 77.3411),
    ("Ooty", "udhagamandalam, udagamandalam", "643001", "Coimbatore", 11.4102, 76.6950),
    ("Palani", "pazhani", "624601", "Coimbatore", 10.4500, 77.5200),
    # Salem (branch: Five Roads)
    ("Five Roads", "5 roads", "636004", "Salem", 11.6643, 78.1460),
    ("Hasthampatti", "hastampatti", "636007", "Salem", 11.6700, 78.1600),
    ("Fairlands", "fair lands", "636016", "Salem", 11.6800, 78.1350),
    ("Suramangalam", "", "636005", "Salem", 11.6720, 78.1170),
    ("Ammapet", "", "636003", "Salem", 11.6510, 78.1800),
    ("Omalur", "", "636455", "Salem", 11.7440, 78.0450),
    ("Yercaud", "", "636601", "Salem", 11.7753, 78.2093),
    ("Rasipuram", "", "637408", "Salem", 11.4600, 78.1800),
    ("Edappadi", "edapadi", "637101", "Salem", 11.5830, 77.8390),
    ("Sankari", "sankagiri", "637301", "Salem", 11.4740, 77.8690),
    ("Mettur", "mettur dam", "636401", "Salem", 11.7865, 77.8007),
    ("Tiruchengode", "thiruchengode", "637211", "Salem", 11.3790, 77.8940),
    ("Namakkal", "", "637001", "Salem", 11.2190, 78.1670),
    ("Attur", "aathur", "636102", "Salem", 11.5940, 78.6010),
    ("Dharmapuri", "", "636701", "Salem", 12.1270, 78.1580),
]

CAPACITY_FIELDS = ("preparation_time", "batch_size", "stations", "daily_capacity",
                   "advance_portions_per_day", "max_bulk_per_day")


def _capacity_for(name: str, category: str) -> dict:
    values = DISH_CAPACITY.get(name) or CATEGORY_CAPACITY.get(category) or (15, 10, 1, 200, 80, 1000)
    return dict(zip(CAPACITY_FIELDS, values))


def seed_locations(db: Session) -> int:
    """Insert the sample branches and localities if those tables are empty, and fill
    capacity values on menu rows created before capacity existed."""
    from app.config import get_settings

    settings = get_settings()
    inserted = 0
    if settings.seed_profile == "salem":
        inserted = sync_salem(db)
    elif not db.scalar(select(func.count(Branch.branch_id))):
        for name, city, address, lat, lng in BRANCHES:
            db.add(Branch(name=name, city=city, address=address, lat=lat, lng=lng,
                          radius_km=settings.delivery_radius_km, open_time=settings.branch_open,
                          close_time=settings.branch_close, closed_dates=[], active=True))
            inserted += 1
    if settings.seed_profile != "salem" and not db.scalar(select(func.count(Locality.locality_id))):
        for name, aliases, pincode, city, lat, lng in LOCALITIES:
            db.add(Locality(name=name, aliases=aliases, pincode=pincode, city=city, lat=lat, lng=lng))
            inserted += 1
    for item in db.scalars(select(MenuItem).where(MenuItem.batch_size.is_(None))):
        for attr, value in _capacity_for(item.food_name, item.category.category_name).items():
            if attr != "preparation_time":  # keep any prep time an admin already set
                setattr(item, attr, value)
    db.commit()
    return inserted


def sync_salem(db: Session) -> int:
    """Make the database a single Salem hotel with the Salem address data. Idempotent and safe on an existing
    database: other kitchens are only deactivated (their past orders stay intact), and address rows are
    matched by (name, kind, block) so admin edits to coordinates survive restarts."""
    from app.config import get_settings
    from app.data import salem

    settings = get_settings()
    name, city, address, lat, lng = salem.KITCHEN
    kitchen = db.scalar(select(Branch).where(Branch.name == name))
    if kitchen is None:
        kitchen = Branch(name=name, city=city, address=address, lat=lat, lng=lng,
                         radius_km=settings.delivery_radius_km, open_time=settings.branch_open,
                         close_time=settings.branch_close, closed_dates=[], active=True)
        db.add(kitchen)
    kitchen.active = True
    for other in db.scalars(select(Branch).where(Branch.name != name, Branch.active.is_(True))):
        other.active = False  # Salem only; history of their orders is kept

    rows: list[dict] = []
    for loc_name, aliases, pin, taluk, la, ln in salem.CITY_LOCALITIES:
        rows.append(dict(name=loc_name, aliases=aliases, pincode=pin or "", kind="city_locality", taluk=taluk,
                         block=None, parent=None, lat=la, lng=ln, approx=True, verified=bool(pin)))
    for loc_name, aliases, pin, taluk, la, ln in salem.TOWNS:
        rows.append(dict(name=loc_name, aliases=aliases, pincode=pin or "", kind="town", taluk=taluk,
                         block=None, parent=None, lat=la, lng=ln, approx=True, verified=bool(pin)))
    coords = {r["name"]: (r["lat"], r["lng"]) for r in rows}
    for lm_name, aliases, parent, verified in salem.LANDMARKS:
        la, ln = coords[parent]
        rows.append(dict(name=lm_name, aliases=aliases, pincode="", kind="landmark", taluk=None, block=None,
                         parent=parent, lat=la, lng=ln, approx=True, verified=verified))
    for block, villages in salem.VILLAGES.items():
        hq = coords.get(salem.BLOCK_TOWNS.get(block, ""), (salem.KITCHEN[3], salem.KITCHEN[4]))
        for village in villages:
            # A village's location is unknown: the agent asks for the nearest town (coordinates unused).
            rows.append(dict(name=village.title(), aliases="", pincode="", kind="village", taluk=None,
                             block=block, parent=salem.BLOCK_TOWNS.get(block), lat=hq[0], lng=hq[1],
                             approx=True, verified=True))

    wanted = {(r["name"], r["kind"], r["block"]) for r in rows}
    existing = {(loc.name, loc.kind, loc.block): loc for loc in db.scalars(select(Locality))}
    for key, loc in existing.items():
        if key not in wanted:
            db.delete(loc)  # earlier sample areas (Chennai, Coimbatore, Namakkal...): orders keep their area name
    inserted = 0
    for r in rows:
        if (r["name"], r["kind"], r["block"]) not in existing:
            db.add(Locality(city=salem.DISTRICT, **r))
            inserted += 1
    db.commit()
    return inserted


def seed_menu(db: Session, force: bool = False) -> int:
    """Insert categories and menu items if the menu is empty (branches and localities
    too). Returns the number of menu rows inserted."""
    seed_locations(db)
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
    for name, cat, price, ftype, _prep, avail, desc, tags in MENU:  # prep time comes from the capacity tables
        if name in existing:
            continue
        db.add(
            MenuItem(
                food_name=name,
                description=desc,
                category_id=cats[cat].category_id,
                price=Decimal(price),
                availability=avail,
                food_type=ftype,
                image_url=f"https://placehold.co/400x300?text={quote_plus(name)}",
                tags=tags,
                **_capacity_for(name, cat),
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
