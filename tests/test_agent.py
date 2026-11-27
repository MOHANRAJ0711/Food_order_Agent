"""Agent tests with a scripted fake Gemini client (no network)."""
from google.genai import types

from app.agent.gemini_agent import FoodOrderAgent
from app.agent.history import HistoryStore, trim_history
from app.agent.tools import ToolExecutor
from app.services import cart_service, customer_service, session_service
from tests.conftest import food_id


# ------------------------------------------------------------------ executor guards
def _new_turn(db, session):
    session_service.begin_turn(db, session)
    db.commit()


def _ready_session(db, session):
    cart_service.add_to_cart(db, session, quantity=2, food_id=food_id(db, "Chicken Biryani"))
    customer_service.set_delivery_details(
        db, session, name="Meera", phone="9123456780", address="7 Lake View Road, Adyar, Chennai")


def test_place_order_requires_confirmation_in_later_turn(db, session):
    _ready_session(db, session)
    _new_turn(db, session)
    ex = ToolExecutor(db, session)

    # Model tries to confirm in the same turn it first asks -> only staged.
    r = ex.execute("place_order", {"confirm": True})
    assert r["status"] == "awaiting_confirmation" and "note" in r
    assert "confirmation_token" not in r
    assert ex.placed_order_id is None

    _new_turn(db, session)  # customer says "yes"
    r = ex.execute("place_order", {"confirm": True})
    assert r["ok"] and r["order"]["order_id"].startswith("ORD-")
    assert ex.placed_order_id == r["order"]["order_id"]

    # A repeat confirm can't create a second order (cart is empty now).
    _new_turn(db, session)
    r = ex.execute("place_order", {"confirm": True})
    assert r["ok"] is False and r["error"] == "cart_empty"


def test_place_order_restages_when_cart_changes(db, session):
    _ready_session(db, session)
    _new_turn(db, session)
    ex = ToolExecutor(db, session)
    ex.execute("place_order", {"confirm": False})
    _new_turn(db, session)
    ex.execute("add_to_cart", {"food_name": "Sprite", "quantity": 1})
    r = ex.execute("place_order", {"confirm": True})
    assert r["status"] == "awaiting_confirmation"


def test_clear_cart_and_cancel_are_two_step(db, session):
    _ready_session(db, session)
    _new_turn(db, session)
    ex = ToolExecutor(db, session)
    assert ex.execute("clear_cart", {"confirm": True})["status"] == "awaiting_confirmation"
    _new_turn(db, session)
    assert ex.execute("clear_cart", {"confirm": True})["action"] == "cleared"

    _ready_session(db, session)
    ex.execute("place_order", {})
    _new_turn(db, session)
    oid = ex.execute("place_order", {"confirm": True})["order"]["order_id"]
    _new_turn(db, session)
    assert ex.execute("cancel_order", {"order_id": oid.lower(), "confirm": True})["status"] == "awaiting_confirmation"
    _new_turn(db, session)
    assert ex.execute("cancel_order", {"order_id": oid, "confirm": True})["order"]["status"] == "Cancelled"


def test_executor_handles_bad_input(db, session):
    ex = ToolExecutor(db, session)
    assert ex.execute("drop_tables", {})["error"] == "unknown_tool"
    assert ex.execute("add_to_cart", {"food_name": "biryani", "quantity": 1})["error"] == "ambiguous_food_name"
    assert ex.execute("add_to_cart", {"food_id": 1, "quantity": 5000})["error"] == "quantity_limit_exceeded"
    # unexpected args (e.g. a price) are ignored, never trusted
    r = ex.execute("add_to_cart", {"food_name": "Sprite", "quantity": 2.0, "price": 1})
    assert r["ok"] and r["unit_price"] == 60
    assert ex.execute("get_food_details", {"food_id": "abc"})["error"] == "invalid_food_id"


# ------------------------------------------------------------------ agent loop
def _fc(name, args):
    return types.Part(function_call=types.FunctionCall(name=name, args=args, id=f"call-{name}"))


def _response(*parts):
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))]
    )


class FakeModels:
    def __init__(self, script):
        self.script = list(script)
        self.requests = []

    def generate_content(self, model, contents, config):
        self.requests.append(list(contents))
        return self.script.pop(0)


class FakeClient:
    def __init__(self, script):
        self.models = FakeModels(script)


def test_agent_loop_executes_parallel_tools_and_replies(sid):
    from app.database import SessionLocal

    with SessionLocal() as db:
        biryani, coke = food_id(db, "Chicken Biryani"), food_id(db, "Coca-Cola")
    client = FakeClient([
        _response(_fc("add_to_cart", {"food_id": biryani, "quantity": 2}),
                  _fc("add_to_cart", {"food_name": "coke", "quantity": 1})),
        _response(types.Part(text="Added 2 Chicken Biryani and 1 Coca-Cola. Your subtotal is 620 rupees.")),
    ])
    agent = FoodOrderAgent(client=client, store=HistoryStore())
    reply = agent.chat(sid, "Add two chicken biryanis and one Coke.")

    assert "620" in reply.reply
    assert [c["name"] for c in reply.tool_calls] == ["add_to_cart", "add_to_cart"]
    assert reply.cart["subtotal"] == 620 and reply.cart["item_count"] == 3
    # second request carried both function responses back to the model
    last = client.models.requests[-1][-1]
    assert len(last.parts) == 2 and last.parts[0].function_response.response["ok"]
    assert coke in [i["food_id"] for i in reply.cart["items"]]

    # history persisted for the next turn
    client.models.script.append(_response(types.Part(text="Anything else?")))
    agent.chat(sid, "thanks")
    assert len(client.models.requests[-1]) == 5  # user, model(calls), tool results, model(text), user


def test_trim_history_keeps_tool_pairs():
    u = lambda t: types.Content(role="user", parts=[types.Part(text=t)])
    m = types.Content(role="model", parts=[_fc("view_cart", {})])
    r = types.Content(role="user", parts=[types.Part(function_response=types.FunctionResponse(name="view_cart", response={}))])
    t = types.Content(role="model", parts=[types.Part(text="ok")])
    hist = [u("1"), m, r, t, u("2"), m, r, t]
    trimmed = trim_history(hist, 5)
    assert trimmed[0].parts[0].text == "2" and len(trimmed) == 4


# ------------------------------------------------------------------ delivery area, timing & big orders
def test_area_and_timing_tools(db, session):
    ex = ToolExecutor(db, session)
    r = ex.execute("check_delivery_area", {"area": "ooty"})
    assert r["ok"] is False and r["error"] == "out_of_service_area" and r["distance_km"] > 50
    r = ex.execute("check_delivery_area", {"area": "600045"})
    assert r["ok"] and r["area"] == "Tambaram" and r["branch_city"] == "Chennai"
    assert ex.execute("estimate_time", {})["error"] == "cart_empty"
    ex.execute("add_to_cart", {"food_name": "Chicken Biryani", "quantity": 2})
    r = ex.execute("estimate_time", {})
    assert r["ok"] and "Tambaram" in r["timing"]["explanation"]
    status = ex.execute("get_shop_status", {})
    assert status["branches"][0]["open_now"] and status["branches"][0]["city"] == "Chennai"


def test_big_order_flow_through_tools(db, session):
    _ready_session(db, session)
    cart_service.update_cart(db, session, quantity=1000, food_id=food_id(db, "Chicken Biryani"))
    _new_turn(db, session)
    ex = ToolExecutor(db, session)
    r = ex.execute("place_order", {"confirm": False})
    assert r["error"] == "needs_advance_booking" and r["notice_days"] == 10
    r = ex.execute("schedule_delivery", {"date": r["earliest_date"], "time": "7 pm"})
    assert r["ok"] and r["timing"]["order_type"] == "scheduled"
    ex.execute("place_order", {"confirm": False})
    _new_turn(db, session)
    r = ex.execute("place_order", {"confirm": True})
    assert r["order"]["status"] == "Scheduled"
    assert ex.execute("schedule_delivery", {"date": "someday", "time": "x"})["error"] == "invalid_schedule"


def test_shop_closed_through_tools(db, session, clock):
    _ready_session(db, session)
    clock.at(23, 30)
    r = ToolExecutor(db, session).execute("place_order", {"confirm": False})
    assert r["error"] == "shop_closed" and r["opens_at"] == "10:00 AM tomorrow"
    assert not cart_service.view_cart(db, session)["is_empty"]  # the cart is kept


def test_schedule_changed_restages(db, session):
    from app.services import order_service

    _ready_session(db, session)
    cart_service.update_cart(db, session, quantity=80, food_id=food_id(db, "Chicken Biryani"))
    _new_turn(db, session)
    ex = ToolExecutor(db, session)
    ex.execute("place_order", {"confirm": False})
    # another customer grabs the stove first
    other = session_service.get_or_create_session(db, "other-session-1234")
    cart_service.add_to_cart(db, other, quantity=80, food_id=food_id(db, "Chicken Biryani"))
    customer_service.set_delivery_details(db, other, name="Ravi", phone="9123400000", address="1 Main Road, Adyar")
    token = order_service.prepare_order(db, other)["confirmation_token"]
    order_service.place_order(db, other.session_id, token)
    _new_turn(db, session)
    r = ex.execute("place_order", {"confirm": True})
    assert r["status"] == "awaiting_confirmation" and "busier" in r["message"]


def test_prompt_snapshot_has_shop_and_area(db, session):
    from app.agent.prompts import build_system_prompt

    prompt = build_system_prompt(db, session)
    assert "Shop status, Chennai kitchen: open until 11:00 PM" in prompt
    assert "Delivery or takeaway: NOT CHECKED YET" in prompt and "Coimbatore" in prompt
    customer_service.check_area(db, session, "Peelamedu")
    prompt = build_system_prompt(db, session)
    assert "Delivery area: Peelamedu" in prompt and "Shop status, Coimbatore kitchen" in prompt
