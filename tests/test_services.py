from decimal import Decimal

import pytest

from app.services import billing_service, cart_service, customer_service, menu_service
from app.services.errors import NotFoundError, ValidationError
from tests.conftest import food_id


# ------------------------------------------------------------------ menu
def test_search_chicken_returns_only_available_chicken(db):
    res = menu_service.search_menu(db, "What chicken dishes are available?")
    names = [r["food_name"] for r in res["results"]]
    assert "Chicken Biryani" in names and "Butter Chicken" in names
    assert all("chicken" in (r["food_name"] + r["description"]).lower() for r in res["results"])
    assert all(r["available"] for r in res["results"])


def test_search_synonym_and_typo(db):
    assert menu_service.search_menu(db, "coke")["results"][0]["food_name"] == "Coca-Cola"
    assert menu_service.search_menu(db, "chicken biriyani")["results"][0]["food_name"] == "Chicken Biryani"


def test_search_veg_filter_inferred(db):
    res = menu_service.search_menu(db, "veg starters")
    assert res["results"] and all(r["food_type"] == "veg" for r in res["results"])


def test_search_flags_unavailable(db):
    res = menu_service.search_menu(db, "fish")
    assert res["results"] == []
    assert "Fish Fry" in res["matching_but_unavailable"]


def test_get_menu_grouped_and_hides_unavailable(db):
    menu = menu_service.get_menu(db)
    cats = [c["category"] for c in menu["categories"]]
    assert cats[0] == "Starters" and "Beverages" in cats
    all_names = [i["food_name"] for c in menu["categories"] for i in c["items"]]
    assert "Fish Fry" not in all_names


def test_resolve_ambiguous_name(db):
    with pytest.raises(ValidationError) as exc:
        menu_service.resolve_food(db, food_name="biryani")
    assert exc.value.code == "ambiguous_food_name"
    assert len(exc.value.details["candidates"]) >= 3


def test_unknown_food(db):
    with pytest.raises(NotFoundError):
        menu_service.resolve_food(db, food_name="sushi platter")
    with pytest.raises(NotFoundError):
        menu_service.get_item(db, 9999)


# ------------------------------------------------------------------ cart
def test_add_duplicate_update_remove(db, session):
    biryani = food_id(db, "Chicken Biryani")
    cart_service.add_to_cart(db, session, quantity=2, food_id=biryani)
    res = cart_service.add_to_cart(db, session, quantity=1, food_name="Coke")
    assert res["food_name"] == "Coca-Cola"
    res = cart_service.add_to_cart(db, session, quantity=1, food_id=biryani)
    assert res["action"] == "increased" and res["quantity_in_cart"] == 3

    res = cart_service.update_cart(db, session, quantity=5, food_name="the biryani")
    assert res["new_quantity"] == 5
    cart = cart_service.view_cart(db, session)
    assert len(cart["items"]) == 2 and cart["subtotal"] == 5 * 280 + 60

    cart_service.update_cart(db, session, quantity=0, food_id=biryani)
    cart_service.remove_from_cart(db, session, food_name="coca-cola")
    assert cart_service.view_cart(db, session)["is_empty"]


@pytest.mark.parametrize("qty", [0, -1, 3001, 1.5, "abc"])
def test_invalid_quantities(db, session, qty):
    with pytest.raises(ValidationError):
        cart_service.add_to_cart(db, session, quantity=qty, food_id=food_id(db, "Sprite"))


def test_cannot_add_unavailable(db, session):
    with pytest.raises(ValidationError) as exc:
        cart_service.add_to_cart(db, session, quantity=1, food_id=food_id(db, "Fish Fry"))
    assert exc.value.code == "item_unavailable"
    assert exc.value.details["alternatives"]


def test_remove_item_not_in_cart(db, session):
    with pytest.raises(NotFoundError):
        cart_service.remove_from_cart(db, session, food_id=food_id(db, "Sprite"))


# ------------------------------------------------------------------ billing
def test_bill_with_delivery_charge(db, session):
    cart_service.add_to_cart(db, session, quantity=1, food_id=food_id(db, "Chicken Biryani"))  # 280
    bill = billing_service.calculate_bill(db, session)
    assert bill["subtotal"] == 280
    assert bill["tax"] == 14.0  # 5%
    assert bill["delivery_charge"] == 40
    assert bill["total_amount"] == 334.0


def test_bill_free_delivery_and_percent_coupon(db, session):
    cart_service.add_to_cart(db, session, quantity=2, food_id=food_id(db, "Chicken Biryani"))  # 560
    bill = billing_service.calculate_bill(db, session, coupon_code="welcome10")
    assert bill["delivery_charge"] == 0
    assert bill["discount"] == 56.0
    assert bill["tax"] == float((Decimal("504") * Decimal("0.05")).quantize(Decimal("0.01")))
    assert bill["total_amount"] == 504 + 25.2
    assert bill["coupon_code"] == "WELCOME10"


def test_invalid_and_ineligible_coupon(db, session):
    cart_service.add_to_cart(db, session, quantity=1, food_id=food_id(db, "Sprite"))
    bill = billing_service.calculate_bill(db, session, coupon_code="FREEFOOD")
    assert bill["discount"] == 0 and any("not valid" in n for n in bill["notes"])
    bill = billing_service.calculate_bill(db, session, coupon_code="FLAT50")
    assert bill["discount"] == 0 and bill["coupon_code"] is None


# ------------------------------------------------------------------ delivery
def test_delivery_details_partial_and_validation(db, session):
    res = customer_service.set_delivery_details(db, session, name="Asha", phone="+91 98765-43210")
    assert res["details"]["phone"] == "9876543210"
    assert res["missing_required_fields"] == ["area", "address"]
    assert session.customer_id is not None

    res = customer_service.set_delivery_details(db, session, address="12", landmark="Near temple")
    assert res["ok"] is False and "address" in res["field_errors"]
    assert res["details"]["landmark"] == "Near temple"

    with pytest.raises(ValidationError):
        customer_service.normalise_phone("12345")
