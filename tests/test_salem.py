"""Salem-only hotel: data sync, landmarks, villages, PIN codes, structured address, order lookup by number +
mobile, existing orders, unfinished carts and the new statuses. Clock frozen at Thu 26 Nov 2026, 1 PM IST."""
import dataclasses
import uuid

import pytest
from sqlalchemy import func, select

from app.data import salem
from app.models import Branch, Locality, MenuItem, OrderStatus
from app.seed import sync_salem
from app.services import (
    cart_service,
    customer_service,
    kitchen_service,
    location_service,
    order_service,
    pincode_service,
    session_service,
    support_service,
)
from app.services.errors import ServiceError
from tests.conftest import food_id


@pytest.fixture
def salem_db(db, monkeypatch):
    """The demo database switched to the Salem hotel exactly like an existing deployment is."""
    sync_salem(db)
    monkeypatch.setattr(customer_service, "salem_profile", lambda: True)
    settings = dataclasses.replace(location_service.get_settings(), delivery_area_rule="district")
    monkeypatch.setattr(location_service, "get_settings", lambda: settings)
    return db


def new_session(db):
    s = session_service.get_or_create_session(db, uuid.uuid4().hex)
    db.commit()
    return s


def error_of(fn, *args, **kwargs) -> ServiceError:
    with pytest.raises(ServiceError) as exc:
        fn(*args, **kwargs)
    return exc.value


def ready_order(db, phone="9840011223", area="Hasthampatti", pin="636007", items=(("Chicken Biryani", 2),)):
    s = new_session(db)
    for name, qty in items:
        cart_service.add_to_cart(db, s, quantity=qty, food_id=food_id(db, name))
    res = customer_service.set_delivery_details(db, s, name="Meena", phone=phone, house_no="21",
                                                street="Gandhi Road", area=area, pincode=pin)
    assert res["complete"], res
    return s


def place(db, s):
    token = order_service.prepare_order(db, s)["confirmation_token"]
    return order_service.place_order(db, s.session_id, token)["order"]


# ------------------------------------------------------------------ data & sync
def test_sync_makes_a_single_salem_hotel_and_keeps_history(db):
    chennai = ready_order(db, area="Adyar", pin=None) if False else None  # noqa: F841 (demo data has no PINs)
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Veg Biryani"))
    customer_service.set_delivery_details(db, s, name="Old", phone="9000000001", address="5 Beach Road, Adyar")
    old_order = place(db, s)
    sync_salem(db)
    sync_salem(db)  # idempotent
    active = list(db.scalars(select(Branch).where(Branch.active.is_(True))))
    assert [b.city for b in active] == ["Salem"]
    kinds = dict(db.execute(select(Locality.kind, func.count()).group_by(Locality.kind)).all())
    assert kinds["village"] == 385 == salem.village_count() and kinds["landmark"] == len(salem.LANDMARKS)
    assert db.scalar(select(func.count()).select_from(Locality).where(Locality.name == "Adyar")) == 0
    assert order_service._load_order(db, old_order["order_id"]).delivery_area == "Adyar"  # history intact


# ------------------------------------------------------------------ locations
@pytest.mark.parametrize("text,area,landmark", [
    ("Hasthampatti", "Hasthampatti", None),
    ("near Sona College", "Suramangalam", "Sona College of Technology"),
    ("opposite New Bus Stand", "Meyyanur", "Salem New Bus Stand"),
    ("behind Periyar University", "Saminaickenpatti", "Periyar University"),
    ("Aragalur", "Aragalur", None),          # a town and a village share the name: the town wins
    ("636016", "Fairlands", None),
    ("5 roads", "Five Roads", None),
])
def test_salem_places_and_landmarks(salem_db, text, area, landmark):
    match = location_service.resolve_area(salem_db, text)
    assert (match.locality.name, match.landmark) == (area, landmark)


def test_village_asks_for_nearest_town(salem_db):
    exc = error_of(location_service.resolve_area, salem_db, "Puliankurichi")
    assert exc.code == "village_needs_town" and exc.details["blocks"] == ["Thalaivasal"]
    exc = error_of(location_service.resolve_area, salem_db, "Dasanaickenpatti")
    assert exc.details["blocks"] == ["Ayothiyapattinam", "Panamarathupatti"]  # same name in two blocks
    match = location_service.resolve_area(salem_db, "Pudupalayam near Konganapuram")
    assert (match.locality.name, match.village) == ("Konganapuram", "Pudupalayam")


def test_village_then_town_flow(salem_db):
    s = new_session(salem_db)
    res = customer_service.set_delivery_details(salem_db, s, area="Ariyagoundampatti")
    assert res["error"] == "village_needs_town" and s.village == "Ariyagoundampatti"
    res = customer_service.set_delivery_details(salem_db, s, town="Veerapandi")
    assert res["details"]["area"] == "Veerapandi" and s.village == "Ariyagoundampatti" and s.branch_id


def test_all_of_salem_district_is_deliverable(salem_db):
    """Owner's rule: inside Salem district = applicable (distance only sets travel time)."""
    assert location_service.resolve_and_route(salem_db, "Mettur").distance_km < 50
    far = location_service.resolve_and_route(salem_db, "Thalaivasal")
    assert far.distance_km > 60 and far.travel_minutes > 150


@pytest.mark.parametrize("text,district", [
    ("Tambaram", "Chengalpattu"), ("Kolathur, Chennai", "Chennai"), ("Hosur", "Krishnagiri"),
    ("near Madurai bus stand", "Madurai"), ("Rasipuram", "Namakkal"), ("Bangalore", "outside Tamil Nadu"),
    ("Dharapuram, Tiruppur", "Tiruppur"),
])
def test_places_outside_salem_district_are_not_applicable(salem_db, text, district):
    exc = error_of(location_service.resolve_area, salem_db, text)
    assert exc.code == "outside_salem_district" and exc.details["district"] == district


@pytest.mark.parametrize("text,area", [
    ("Kolathur", "Kolathur"),            # Salem's Kolathur, not Chennai's
    ("Dharapuram", None),                # a Salem village (Kadayampatti block), not Tiruppur's taluk
])
def test_salem_names_win_over_other_districts(salem_db, text, area):
    if area:
        assert location_service.resolve_area(salem_db, text).locality.name == area
    else:
        assert error_of(location_service.resolve_area, salem_db, text).code == "village_needs_town"


def test_radius_rule_still_available(salem_db, monkeypatch):
    settings = dataclasses.replace(location_service.get_settings(), delivery_area_rule="radius")
    monkeypatch.setattr(location_service, "get_settings", lambda: settings)
    assert error_of(location_service.resolve_and_route, salem_db, "Attur").code == "out_of_service_area"


def test_location_is_asked_first(salem_db):
    from app.agent.gemini_agent import FoodOrderAgent
    from app.agent.tools import ToolExecutor

    s = new_session(salem_db)
    ex = ToolExecutor(salem_db, s, caller_said=["two chicken biryani"])
    r = ex.execute("add_to_cart", {"food_name": "Chicken Biryani", "quantity": 2})
    assert "delivery or takeaway" in r["next_step"]
    r = ex.execute("set_delivery_details", {"area": "Tambaram"})
    assert r["error"] == "outside_salem_district"
    assert "only within Salem district" in FoodOrderAgent._fallback_after_tools(salem_db, s, ex)


# ------------------------------------------------------------------ PIN codes
@pytest.mark.parametrize("pin,area,status", [
    ("636007", "Hasthampatti", "verified"), ("636 007", "Peramanur", "verified"),
    ("636011", "Saminaickenpatti", "verified"), ("636455", "Omalur", "verified"),
    ("636007", "Fairlands", "pin_mismatch"), ("636999", "Fairlands", "unverified_pin"),
    ("636015", "Fairlands", "unverified_pin"),  # not in the owner's list: never assumed
    ("12345", "Fairlands", "invalid_pin"), ("063600", "Fairlands", "invalid_pin"),
])
def test_pin_validation_never_guesses(salem_db, pin, area, status):
    assert pincode_service.validate(salem_db, pin, area)["status"] == status


def test_pin_is_never_filled_in_and_is_required(salem_db):
    s = new_session(salem_db)
    res = customer_service.set_delivery_details(salem_db, s, name="Ravi", phone="9000011111", house_no="12",
                                                street="Cherry Road", area="Hasthampatti")
    assert s.pincode is None and "pincode" in res["missing_required_fields"]
    res = customer_service.set_delivery_details(salem_db, s, pincode="636016")
    assert res["pincode_check"]["status"] == "pin_mismatch" and s.pincode_verified is False
    res = customer_service.set_delivery_details(salem_db, s, pincode="636007")
    assert res["complete"] and s.pincode_verified is True
    assert s.delivery_address == "12, Cherry Road, Hasthampatti, Salem 636007"


def test_order_snapshot_keeps_pin_and_village(salem_db):
    s = new_session(salem_db)
    cart_service.add_to_cart(salem_db, s, quantity=1, food_id=food_id(salem_db, "Veg Biryani"))
    customer_service.set_delivery_details(salem_db, s, name="Kumar", phone="9000022222", house_no="3",
                                          street="Temple Street", area="Ariyagoundampatti", town="Veerapandi",
                                          pincode="636308")
    order = order_service._load_order(salem_db, place(salem_db, s)["order_id"])
    assert (order.village, order.town, order.pincode, order.pincode_verified) == \
        ("Ariyagoundampatti", "Veerapandi", "636308", False)  # 636308 isn't in the owner's list


# ------------------------------------------------------------------ order lookup on a new call
@pytest.mark.parametrize("spoken", ["O R D 2 6 1 1 2 6 A B 1 2 C", "ord 261126 ab12c", "ORD-261126-AB12C",
                                    "ord-261126-ab12c"])
def test_spoken_order_id_normalised(spoken):
    assert order_service.normalise_order_id(spoken) == "ORD-261126-AB12C"


def test_lookup_needs_order_number_and_its_mobile(salem_db):
    order = place(salem_db, ready_order(salem_db, phone="9840011223"))
    caller = new_session(salem_db)  # a brand-new call
    spoken = " ".join(order["order_id"].replace("-", ""))
    assert order_service.track_order(salem_db, caller, spoken, phone="98400 11223")["order"]["order_id"] == order["order_id"]
    wrong_phone = error_of(order_service.track_order, salem_db, new_session(salem_db), order["order_id"], "9000000000")
    no_such = error_of(order_service.track_order, salem_db, new_session(salem_db), "ORD-261126-ZZZZZ", "9840011223")
    assert wrong_phone.message == no_such.message  # can't probe which order numbers exist


def test_lookup_attempts_are_limited(salem_db):
    s = new_session(salem_db)
    for _ in range(4):
        assert error_of(order_service.track_order, salem_db, s, "ORD-261126-ZZZZZ", "9000000000").code == "order_not_found"
    assert error_of(order_service.track_order, salem_db, s, "ORD-261126-ZZZZZ", "9000000000").code == "lookup_limit_reached"


# ------------------------------------------------------------------ existing orders & unfinished carts
def test_active_orders_reported_when_phone_given(salem_db):
    order = place(salem_db, ready_order(salem_db, phone="9840055555"))
    s = new_session(salem_db)
    res = customer_service.set_delivery_details(salem_db, s, phone="9840055555", name="Meena")
    assert res["active_orders"][0]["order_id"] == order["order_id"]
    assert "2 x Chicken Biryani" in res["active_orders"][0]["items"]
    other = customer_service.set_delivery_details(salem_db, new_session(salem_db), phone="9840066666", name="Arun")
    assert "active_orders" not in other  # never someone else's


def test_unfinished_cart_from_dropped_call_can_be_restored(salem_db):
    dropped = new_session(salem_db)
    cart_service.add_to_cart(salem_db, dropped, quantity=3, food_id=food_id(salem_db, "Butter Naan"), note="extra butter")
    customer_service.set_delivery_details(salem_db, dropped, phone="9840077777", name="Lakshmi")
    fresh = new_session(salem_db)  # the caller rings again: empty cart
    assert cart_service.view_cart(salem_db, fresh)["is_empty"]
    res = customer_service.set_delivery_details(salem_db, fresh, phone="9840077777")
    assert res["unfinished_cart"] == [{"food_name": "Butter Naan", "quantity": 3, "note": "extra butter"}]
    cart = customer_service.restore_draft(salem_db, fresh)["cart"]
    assert cart["items"][0]["quantity"] == 3 and cart_service.view_cart(salem_db, dropped)["is_empty"]
    assert error_of(customer_service.restore_draft, salem_db, fresh).code == "no_draft"  # only once


# ------------------------------------------------------------------ statuses, hand-off
def test_ready_status_and_rejected_frees_capacity(salem_db, clock, monkeypatch):
    settings = dataclasses.replace(order_service.get_settings(), simulate_order_progress=True)
    monkeypatch.setattr(order_service, "get_settings", lambda: settings)
    s = ready_order(salem_db, items=(("Chicken Biryani", 200),))
    oid = place(salem_db, s)["order_id"]
    clock.advance(2 + 75)  # accept window + 3 rounds of biryani
    assert order_service.track_order(salem_db, s, oid)["order"]["status"] == OrderStatus.READY
    biryani = salem_db.get(MenuItem, food_id(salem_db, "Chicken Biryani"))
    branch = s.branch_id
    today = kitchen_service.to_local(clock.now).date()
    assert kitchen_service.remaining_on(salem_db, branch, biryani, today) == 100
    order_service.update_status(salem_db, oid, "Rejected")
    assert kitchen_service.remaining_on(salem_db, branch, biryani, today) == 300


def test_handoff_does_not_promise_a_callback_time(salem_db):
    s = new_session(salem_db)
    customer_service.set_delivery_details(salem_db, s, phone="9840088888", name="Selvi")
    msg = support_service.request_human(salem_db, s, "Payment dispute")["message"]
    assert "Don't promise a time" in msg and "minutes" not in msg


# ------------------------------------------------------------------ fallback replies (AI busy after tools ran)
def test_fallback_speaks_from_backend_results(salem_db):
    from app.agent.gemini_agent import FoodOrderAgent
    from app.agent.tools import ToolExecutor

    s = new_session(salem_db)
    ex = ToolExecutor(salem_db, s)
    ex.execute("set_delivery_details", {"name": "Ravi", "phone": "9840022222", "house_no": "5", "street": "Cherry Road",
                                        "area": "Fairlands", "pincode": "636007"})
    reply = FoodOrderAgent._fallback_after_tools(salem_db, s, ex)
    assert "PIN 636007 is for" in reply and "check your PIN" in reply  # never "I've saved your details"

    ex = ToolExecutor(salem_db, new_session(salem_db))
    ex.execute("set_delivery_details", {"area": "Ariyagoundampatti"})
    assert "Which town is Ariyagoundampatti nearest to?" in FoodOrderAgent._fallback_after_tools(salem_db, s, ex)

    order = place(salem_db, ready_order(salem_db, phone="9840099999"))
    caller = new_session(salem_db)
    ex = ToolExecutor(salem_db, caller)
    ex.execute("track_order", {"order_id": order["order_id"].replace("-", ""), "phone": "9840099999"})
    reply = FoodOrderAgent._fallback_after_tools(salem_db, caller, ex)
    assert order["order_id"] in reply and "confirmed" in reply and "trouble" not in reply


def test_model_mistakes_are_caught(salem_db):
    """Seen live on the free model: truncated spelled-out ids and template placeholders."""
    from app.agent.tools import ToolExecutor

    order = place(salem_db, ready_order(salem_db, phone="9840012121"))
    spelled = " ".join(order["order_id"].replace("-", ""))
    caller = new_session(salem_db)
    ex = ToolExecutor(salem_db, caller, caller_said=[f"my order number is {spelled}", "mobile 9840012121"])
    r = ex.execute("track_order", {"order_id": order["order_id"][:10].replace("-", ""), "phone": "9840012121"})
    assert r["ok"] and r["order"]["order_id"] == order["order_id"]

    s = new_session(salem_db)
    r = ToolExecutor(salem_db, s).execute("set_delivery_details", {
        "area": "Sona College", "name": "[name]", "phone": "[phone]", "house_no": "<house_no>", "pincode": "unknown"})
    assert s.delivery_name is None and s.house_no is None and s.pincode is None and s.delivery_area == "Suramangalam"


def test_fallback_reads_back_a_staged_order(salem_db):
    from app.agent.gemini_agent import FoodOrderAgent
    from app.agent.tools import ToolExecutor

    s = ready_order(salem_db, phone="9840013131")
    session_service.begin_turn(salem_db, s)
    salem_db.commit()
    ex = ToolExecutor(salem_db, s)
    ex.execute("place_order", {"confirm": False})
    reply = FoodOrderAgent._fallback_after_tools(salem_db, s, ex)
    assert "Your total is 588 rupees, delivered to 21, Gandhi Road, Hasthampatti, Salem 636007" in reply
    assert reply.endswith("Shall I place the order?")


def test_structured_parts_win_over_a_partial_free_text_address(salem_db):
    s = new_session(salem_db)
    customer_service.set_delivery_details(salem_db, s, area="Hasthampatti")
    customer_service.set_delivery_details(salem_db, s, address="21 Gandhi Road", house_no="21", street="Gandhi Road",
                                          pincode="636007")
    assert s.delivery_address == "21, Gandhi Road, Hasthampatti, Salem 636007"


def test_grounding_allows_backend_order_facts():
    from app.agent.grounding import ground_reply

    sources = ['{"active_orders": [{"order_id": "ORD-261127-AB12C", "status": "Confirmed"}]}']
    text = "I can see your order ORD-261127-AB12C is confirmed."
    assert ground_reply(text, sources, None, {"set_delivery_details"})[0] == text
    assert ground_reply("Your order has been placed.", sources, None, {"set_delivery_details"})[0] == ""


def test_landmark_then_asks_door_and_street_and_village_field_checked(salem_db):
    from app.agent.gemini_agent import FoodOrderAgent
    from app.agent.tools import ToolExecutor

    s = new_session(salem_db)
    ex = ToolExecutor(salem_db, s)
    ex.execute("set_delivery_details", {"area": "Sona College"})
    assert FoodOrderAgent._fallback_after_tools(salem_db, s, ex).endswith("What's the door number and street?")

    v = new_session(salem_db)
    ex = ToolExecutor(salem_db, v)
    r = ex.execute("set_delivery_details", {"village": "Ariyagoundampatti"})
    assert r["error"] == "village_needs_town"
    assert "Which town is Ariyagoundampatti nearest to?" in FoodOrderAgent._fallback_after_tools(salem_db, v, ex)


@pytest.mark.parametrize("said,area", [
    ("Delivery, Hasthampatti ku", "Hasthampatti"), ("I'm near Sona College", "Suramangalam"),
    ("Rendu chicken biryani venum", None), ("Five chicken biryani please", None), ("Tambaram", None),
])
def test_area_captured_from_what_the_caller_said(salem_db, said, area):
    from app.agent.tools import ToolExecutor

    s = new_session(salem_db)
    ToolExecutor(salem_db, s).auto_capture_area(said)
    assert s.delivery_area == area


def test_backend_replies_follow_the_callers_language(salem_db):
    from app.agent.gemini_agent import FoodOrderAgent
    from app.agent.tools import ToolExecutor

    s = new_session(salem_db)
    ex = ToolExecutor(salem_db, s, caller_said=["rendu chicken biryani"])
    ex.execute("add_to_cart", {"food_name": "Chicken Biryani", "quantity": 2})
    ex.execute("set_delivery_details", {"area": "Tambaram"})
    tamil = FoodOrderAgent._fallback_after_tools(salem_db, s, ex, "ta-IN")
    assert "சேலம் மாவட்டத்துக்குள்ள" in tamil and "2 Chicken Biryani" in tamil
    assert "only within Salem district" in FoodOrderAgent._fallback_after_tools(salem_db, s, ex, "en-IN")


def test_voice_is_chosen_by_script():
    from app.voice.tts import edge_voice_for

    assert edge_voice_for("வணக்கம் சார்") == "ta-IN-PallaviNeural"
    assert edge_voice_for("नमस्ते") == "hi-IN-SwaraNeural"
    assert edge_voice_for("Vanakkam sir, delivery or takeaway?") == "en-IN-NeerjaExpressiveNeural"
