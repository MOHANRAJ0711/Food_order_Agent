"""Customer-scenario coverage: customisation, takeaway, address checks, recommendations,
editing placed orders, large-quantity read-back, human hand-off and failure handling.
Clock is frozen (conftest): Thu 26 Nov 2026, 1:00 PM IST."""
import dataclasses
import uuid

import pytest
from sqlalchemy.exc import OperationalError

from app.agent.tools import TOOL_NAMES, ToolExecutor
from app.models import MenuItem, OrderStatus
from app.services import (
    billing_service,
    cart_service,
    customer_service,
    menu_service,
    order_service,
    session_service,
    support_service,
)
from app.services.errors import ServiceError
from tests.conftest import food_id


def new_session(db):
    s = session_service.get_or_create_session(db, uuid.uuid4().hex)
    db.commit()
    return s


def turn(db, s):
    session_service.begin_turn(db, s)
    db.commit()


def error_of(fn, *args, **kwargs) -> ServiceError:
    with pytest.raises(ServiceError) as exc:
        fn(*args, **kwargs)
    return exc.value


def place(db, s):
    token = order_service.prepare_order(db, s)["confirmation_token"]
    return order_service.place_order(db, s.session_id, token)["order"]


def delivery_ready(db, s, area="Adyar"):
    customer_service.set_delivery_details(db, s, name="Divya", phone=f"98{uuid.uuid4().int % 10**8:08d}",
                                          address="12 Beach Road", area=area)


# ------------------------------------------------------------------ P04: customisation
def test_customisation_note_flows_to_order(db):
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=2, food_id=food_id(db, "Chicken Biryani"), note="  less   spicy ")
    assert cart_service.view_cart(db, s)["items"][0]["note"] == "less spicy"
    cart_service.set_note(db, s, "less spicy, no onion", food_name="chicken biryani")
    delivery_ready(db, s)
    order = place(db, s)
    assert order["items"][0]["note"] == "less spicy, no onion"


def test_note_change_after_quote_needs_reconfirmation(db):
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Veg Biryani"))
    delivery_ready(db, s)
    token = order_service.prepare_order(db, s)["confirmation_token"]
    cart_service.set_note(db, s, "extra raita", food_name="Veg Biryani")
    assert error_of(order_service.place_order, db, s.session_id, token).code == "order_changed"


def test_note_validation_and_clearing(db):
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Sprite"), note="no ice")
    assert error_of(cart_service.set_note, db, s, "x" * 151, food_name="Sprite").code == "note_too_long"
    assert cart_service.set_note(db, s, "none", food_name="Sprite")["note"] is None


# ------------------------------------------------------------------ P14: takeaway
def test_takeaway_flow(db):
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=2, food_id=food_id(db, "Chicken Biryani"))
    r = customer_service.set_order_type(db, s, "takeaway", "Covai")
    assert r["city"] == "Coimbatore"
    customer_service.set_delivery_details(db, s, name="Karthik", phone="9001234567")
    details = customer_service.get_delivery_details(s, db)
    assert details["complete"] and details["pickup_from"]["city"] == "Coimbatore"  # no address needed
    bill = billing_service.calculate_bill(db, s)
    assert bill["delivery_charge"] == 0 and bill["order_type"] == "takeaway"
    timing = order_service.estimate_time(db, s)["timing"]
    assert timing["fulfilment"] == "takeaway" and timing["minutes_from_now"] == 2 + 25 + 5
    order = place(db, s)
    assert order["fulfilment"] == "takeaway" and order["total_amount"] == 588  # 560 + 5% tax, no delivery
    assert order["delivery"]["address"].startswith("Takeaway from Spice Route - Gandhipuram")


def test_takeaway_ignores_radius_and_can_switch_back(db):
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Sprite"))
    assert customer_service.set_order_type(db, s, "pick up", "Ooty")["city"] == "Coimbatore"  # nearest kitchen
    assert error_of(customer_service.set_order_type, db, new_session(db), "takeaway").code == "pickup_branch_missing"
    delivery_ready(db, s, area="Velachery")
    customer_service.set_order_type(db, s, "delivery")
    assert customer_service.get_delivery_details(s, db)["delivery_from"]["city"] == "Chennai"
    assert billing_service.calculate_bill(db, s)["delivery_charge"] == 40


def test_takeaway_status_waits_at_counter(db, clock, monkeypatch):
    settings = dataclasses.replace(order_service.get_settings(), simulate_order_progress=True)
    monkeypatch.setattr(order_service, "get_settings", lambda: settings)
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Veg Biryani"))
    customer_service.set_order_type(db, s, "takeaway", "Salem")
    customer_service.set_delivery_details(db, s, name="Mani", phone="9001234500")
    oid = place(db, s)["order_id"]
    clock.advance(40)
    assert order_service.track_order(db, s, oid)["order"]["status"] == OrderStatus.READY_FOR_PICKUP
    clock.advance(300)
    assert order_service.track_order(db, s, oid)["order"]["status"] == OrderStatus.READY_FOR_PICKUP


# ------------------------------------------------------------------ N05 / P13 / N06: address
def test_address_without_door_number_is_flagged(db):
    s = new_session(db)
    r = customer_service.set_delivery_details(db, s, name="Ravi", phone="9000000011", address="Beach Road, Adyar")
    assert "door" in r["address_check"]
    r = customer_service.set_delivery_details(db, s, address="Flat 4B, 12 Beach Road, Adyar")
    assert "address_check" not in r


# ------------------------------------------------------------------ P06: recommendations
def test_recommendations_are_available_and_follow_sales(db):
    r = menu_service.recommendations(db, food_type="veg")
    assert r["recommendations"] and all(x["food_type"] == "veg" and x["available"] for x in r["recommendations"])
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=10, food_id=food_id(db, "Egg Biryani"))
    delivery_ready(db, s)
    place(db, s)
    top = menu_service.recommendations(db)["recommendations"][0]
    assert top["food_name"] == "Egg Biryani" and top["why"] == "popular with our customers"


# ------------------------------------------------------------------ P10 / P11: change a placed order
def test_edit_order_before_cooking(db):
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=2, food_id=food_id(db, "Chicken Biryani"), note="less spicy")
    delivery_ready(db, s)
    order = place(db, s)
    assert order_service.prepare_edit(db, s, order["order_id"])["status"] == "awaiting_confirmation"
    r = order_service.edit_order(db, s, order["order_id"])
    assert r["cart"]["items"][0]["quantity"] == 2 and r["cart"]["items"][0]["note"] == "less spicy"
    assert order_service._load_order(db, order["order_id"]).order_status == OrderStatus.CANCELLED
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Coca-Cola"))
    new = place(db, s)
    assert new["order_id"] != order["order_id"] and len(new["items"]) == 2


def test_edit_refused_once_cooking_started(db, clock):
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Veg Biryani"))
    delivery_ready(db, s)
    oid = place(db, s)["order_id"]
    clock.advance(3)  # accept window over: cooking started
    assert error_of(order_service.prepare_edit, db, s, oid).code == "not_editable"


def test_edit_order_tool_is_two_step(db):
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Veg Biryani"))
    delivery_ready(db, s)
    oid = place(db, s)["order_id"]
    turn(db, s)
    ex = ToolExecutor(db, s)
    assert ex.execute("edit_order", {"order_id": oid, "confirm": True})["status"] == "awaiting_confirmation"
    turn(db, s)
    assert ex.execute("edit_order", {"order_id": oid, "confirm": True})["reopened_order_id"] == oid


# ------------------------------------------------------------------ N03 / T10: quantity read-back
def test_large_quantity_needs_read_back(db):
    s = new_session(db)
    turn(db, s)
    ex = ToolExecutor(db, s)
    r = ex.execute("add_to_cart", {"food_name": "Coca-Cola", "quantity": 200})
    assert r["error"] == "confirm_quantity" and "200 Coca-Cola" in r["message"]
    assert ex.execute("add_to_cart", {"food_name": "Coca-Cola", "quantity": 200})["error"] == "confirm_quantity"
    turn(db, s)  # customer: "yes, 200"
    ex = ToolExecutor(db, s)
    assert ex.execute("add_to_cart", {"food_name": "Coca-Cola", "quantity": 200})["quantity_in_cart"] == 200
    assert ex.execute("add_to_cart", {"food_name": "Sprite", "quantity": 15})["ok"]  # normal sizes go straight in
    r = ex.execute("update_cart", {"food_name": "Sprite", "quantity": 50})
    assert r["error"] == "confirm_quantity"


# ------------------------------------------------------------------ N12: human hand-off
def test_human_support_request(db):
    s = new_session(db)
    r = support_service.request_human(db, s, "Food arrived cold, customer is upset")
    assert "mobile number" in r["message"] and "promise" in r["message"]
    customer_service.set_delivery_details(db, s, name="Asha", phone="9000099999")
    r = support_service.request_human(db, s, "Wants to speak to a manager")
    assert "9000099999" in r["message"]
    assert len(support_service.list_requests(db)["requests"]) == 2
    assert error_of(support_service.request_human, db, s, "   ").code == "reason_missing"


# ------------------------------------------------------------------ T05 / T04: failures never look like success
def test_database_failure_during_place_order_is_not_success(db, monkeypatch):
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Veg Biryani"))
    delivery_ready(db, s)
    turn(db, s)
    ex = ToolExecutor(db, s)
    ex.execute("place_order", {"confirm": False})
    turn(db, s)

    def boom(*a, **k):
        raise OperationalError("INSERT", {}, Exception("connection lost"))

    monkeypatch.setattr(order_service, "place_order", boom)
    r = ex.execute("place_order", {"confirm": True})
    assert r["ok"] is False and r["error"] == "internal_error" and ex.placed_order_id is None


def test_database_outage_returns_503_not_500(client, sid, monkeypatch):
    from app.api import sessions

    def boom(*a, **k):
        raise OperationalError("SELECT", {}, Exception("server closed the connection"))

    monkeypatch.setattr(sessions.cart_service, "view_cart", boom)
    r = client.get(f"/api/sessions/{sid}/cart")
    assert r.status_code == 503 and r.json()["error"] == "database_unavailable"
    assert "check its status before ordering again" in r.json()["message"]


# ------------------------------------------------------------------ T12: price changes before confirmation
def test_price_change_between_quote_and_confirm(db):
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Veg Biryani"))
    delivery_ready(db, s)
    token = order_service.prepare_order(db, s)["confirmation_token"]
    db.get(MenuItem, food_id(db, "Veg Biryani")).price = 230
    db.commit()
    assert error_of(order_service.place_order, db, s.session_id, token).code == "price_changed"


# ------------------------------------------------------------------ T13: the agent can't reach admin powers
def test_agent_has_no_admin_tools(db):
    assert not {"update_status", "set_availability", "update_capacity", "update_branch"} & TOOL_NAMES
    r = ToolExecutor(db, new_session(db)).execute("update_status", {"order_id": "X", "status": "Delivered"})
    assert r["error"] == "unknown_tool"


# ------------------------------------------------------------------ T01: speech-to-text produced nothing
def test_voice_with_no_speech_asks_to_repeat(client, sid, monkeypatch):
    from app.api import chat

    monkeypatch.setattr(chat.stt, "transcribe", lambda *a, **k: "")
    r = client.post("/api/voice/chat", data={"session_id": sid}, files={"audio": ("a.wav", b"0" * 2000, "audio/wav")})
    assert r.status_code == 200 and "couldn't hear" in r.json()["reply"]


# ------------------------------------------------------------------ regressions found in the live scenario run
def test_edit_merges_items_already_in_cart(db):
    """P10: the agent staged the edit and added the extra dish in the same turn."""
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Veg Biryani"))
    delivery_ready(db, s)
    oid = place(db, s)["order_id"]
    order_service.prepare_edit(db, s, oid)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Gulab Jamun"))
    cart = order_service.edit_order(db, s, oid)["cart"]
    assert sorted((i["food_name"], i["quantity"]) for i in cart["items"]) == [("Gulab Jamun", 1), ("Veg Biryani", 1)]


def test_quantity_already_read_back_is_not_asked_twice(db):
    """N03: the assistant asked "200 Coca-Cola?" by itself; the customer's yes must be enough."""
    s = new_session(db)
    turn(db, s)
    ex = ToolExecutor(db, s, previous_reply="Just to confirm, did you want 200 cans of Coca-Cola?")
    assert ex.execute("add_to_cart", {"food_name": "Coca-Cola", "quantity": 200})["quantity_in_cart"] == 200
    ex = ToolExecutor(db, s, previous_reply="Just to confirm, 20 Sprite?")  # different number: still asks
    assert ex.execute("add_to_cart", {"food_name": "Sprite", "quantity": 2000})["error"] == "confirm_quantity"


def test_llm_failure_after_tools_does_not_invite_a_double_add(sid):
    """N10: Gemini failed after add_to_cart ran; the client got an error, retried, and the cart doubled."""
    from google.genai import types

    from app.agent.gemini_agent import FoodOrderAgent
    from app.agent.gemini_client import LLMUnavailableError
    from app.agent.history import HistoryStore
    from app.database import SessionLocal

    class Models:
        calls = 0

        def generate_content(self, model, contents, config):
            Models.calls += 1
            if Models.calls == 1:
                call = types.Part(function_call=types.FunctionCall(
                    name="add_to_cart", args={"food_name": "Sprite", "quantity": 2}, id="c1"))
                return types.GenerateContentResponse(candidates=[types.Candidate(
                    content=types.Content(role="model", parts=[call]))])
            raise LLMUnavailableError("busy")

    class Client:
        models = Models()

    agent = FoodOrderAgent(client=Client(), store=HistoryStore())
    import app.agent.gemini_agent as ga
    ga.generate_with_retry, original = (lambda client, model, contents, config:
                                        client.models.generate_content(model, contents, config)), ga.generate_with_retry
    try:
        reply = agent.chat(sid, "two sprites please")
    finally:
        ga.generate_with_retry = original
    assert "2 Sprite" in reply.reply and reply.cart["item_count"] == 2
    with SessionLocal() as db:
        assert cart_service.view_cart(db, session_service.get_or_create_session(db, sid))["item_count"] == 2


def test_language_note_for_indian_scripts():
    from app.agent.gemini_agent import language_note

    assert "Tamil" in language_note("எனக்கு ஒரு வெஜ் பிரியாணி வேண்டும்")
    assert "Hindi" in language_note("मुझे दो बिरयानी चाहिए")
    assert language_note("two chicken biryani") == ""


def test_fallback_reports_a_cancellation_that_happened(db):
    """N15: Gemini failed right after cancel_order succeeded; the reply must say it's cancelled."""
    from app.agent.gemini_agent import FoodOrderAgent

    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Veg Biryani"))
    delivery_ready(db, s)
    oid = place(db, s)["order_id"]
    ex = ToolExecutor(db, s)
    ex.results.append(("cancel_order", order_service.cancel_order(db, s, oid, skip_token=True)))
    reply = FoodOrderAgent._fallback_after_tools(db, s, ex)
    assert f"{oid} is cancelled" in reply and "say that once more" not in reply


def _wav(samples):
    import io
    import struct
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


def test_silence_is_never_sent_to_the_transcriber():
    """T01: 2 s of silence was transcribed as 'Paneer Tikka' and added to the cart."""
    import math

    from app.voice import stt

    class Boom:
        class models:
            @staticmethod
            def generate_content(**kw):
                raise AssertionError("silence must not reach the model")

    assert stt.transcribe(_wav([0] * 32000), "audio/wav", client=Boom()) == ""
    assert stt.transcribe(_wav([30, -25] * 16000), "audio/wav", client=Boom()) == ""  # faint room noise
    tone = [int(6000 * math.sin(i / 8)) for i in range(4000)]
    assert not stt._is_silent_wav(_wav([0] * 28000 + tone))  # a short word in a quiet clip is still speech


def test_chosen_language_reaches_agent_and_transcriber():
    """'Language not working': the Tamil setting used to change only the browser engines."""
    from app.agent.gemini_agent import language_note
    from app.voice.stt import build_transcribe_prompt

    assert "ONLY in Tamil script" in language_note("rendu chicken biryani venum", "ta-IN")
    assert "ONLY in Hindi script" in language_note("do biryani chahiye", "hi-IN")
    assert language_note("two biryani", "en-IN") == ""
    assert "Tamil" in language_note("ok", None) or language_note("ok", None) == ""
    assert "Tamil script" in build_transcribe_prompt(["Veg Biryani"], ["Velachery"], "ta-IN")
    assert "Velachery" in build_transcribe_prompt(["Veg Biryani"], ["Velachery"], None)


def test_voice_and_text_endpoints_pass_the_language(client, sid, monkeypatch):
    from app.api import chat

    seen = {}
    monkeypatch.setattr(chat.stt, "transcribe", lambda data, mime, client=None, language=None: seen.setdefault("stt", language) and "")
    client.post("/api/voice/chat", data={"session_id": sid, "language": "ta-IN"},
                files={"audio": ("a.wav", b"0" * 2000, "audio/wav")})
    assert seen["stt"] == "ta-IN"


@pytest.mark.parametrize("heard,area", [
    ("12 Gandhi Road, Villachery", "Velachery"), ("Villa Cherry", "Velachery"), ("Rasipuram", "Rasipuram"),
    ("RS Puram", "RS Puram"), ("Thambaram", "Tambaram"), ("Sholinganallur", "Sholinganallur"),
])
def test_area_survives_speech_to_text_spellings(db, heard, area):
    from app.services import location_service

    assert location_service.resolve_locality(db, heard).name == area


def test_end_call_waits_for_pending_confirmation(db):
    s = new_session(db)
    cart_service.add_to_cart(db, s, quantity=1, food_id=food_id(db, "Veg Biryani"))
    delivery_ready(db, s)
    turn(db, s)
    ex = ToolExecutor(db, s)
    ex.execute("place_order", {"confirm": False})  # waiting for the customer's yes
    assert ex.execute("end_call", {})["error"] == "awaiting_confirmation" and not ex.end_call
    session_service.clear_pending(s)
    assert ex.execute("end_call", {})["ok"] and ex.end_call
