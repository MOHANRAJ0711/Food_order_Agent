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
        db, session, name="Meera", phone="9123456780", address="7 Lake View Road, Chennai")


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
    assert ex.execute("add_to_cart", {"food_id": 1, "quantity": 500})["error"] == "quantity_limit_exceeded"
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
