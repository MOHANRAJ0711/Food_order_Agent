"""Gemini tool declarations and the executor that maps tool calls onto the
validated service layer.

The LLM only ever chooses a tool and supplies arguments. Everything else —
prices, availability, bills, order ids, status, confirmation enforcement —
happens here and in `app.services`. Session/customer identity is injected
from the server-side session, never taken from the model.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AgentSession, Branch
from app.services import (
    billing_service,
    cart_service,
    customer_service,
    kitchen_service,
    menu_service,
    order_service,
    session_service,
    support_service,
)
from app.services.errors import ConflictError, ServiceError

log = logging.getLogger(__name__)

S, I, N, B, O = "STRING", "INTEGER", "NUMBER", "BOOLEAN", "OBJECT"


def _obj(properties: dict | None = None, required: list[str] | None = None) -> dict:
    schema: dict[str, Any] = {"type": O, "properties": properties or {}}
    if required:
        schema["required"] = required
    return schema


FOOD_REF = {
    "food_id": {"type": I, "description": "Menu food_id (preferred; get it from search_menu / view_cart)."},
    "food_name": {"type": S, "description": "Dish name as the customer said it, if food_id is unknown."},
}

TOOL_DECLARATIONS: list[dict] = [
    {
        "name": "search_menu",
        "description": "Search the menu by dish name, ingredient, category or natural-language description "
                       "(e.g. 'chicken', 'something sweet', 'veg starters'). Returns only available items "
                       "plus names of matching unavailable items.",
        "parameters": _obj({
            "query": {"type": S, "description": "Search text."},
            "food_type": {"type": S, "enum": ["veg", "non-veg"], "description": "Optional diet filter."},
            "max_price": {"type": N, "description": "Optional maximum price per item."},
        }, ["query"]),
    },
    {
        "name": "get_menu",
        "description": "Get the full list of currently available menu items grouped by category.",
        "parameters": _obj(),
    },
    {
        "name": "check_availability",
        "description": "Check whether a specific menu item is currently available.",
        "parameters": _obj({"food_id": FOOD_REF["food_id"]}, ["food_id"]),
    },
    {
        "name": "get_food_details",
        "description": "Get price, description, category, diet type and preparation time of a menu item.",
        "parameters": _obj({"food_id": FOOD_REF["food_id"]}, ["food_id"]),
    },
    {
        "name": "add_to_cart",
        "description": "Add a menu item to the customer's cart. If it is already in the cart the quantity is "
                       "increased. Call once per distinct dish (parallel calls are fine).",
        "parameters": _obj({
            **FOOD_REF,
            "quantity": {"type": I, "description": "How many to add (default 1)."},
            "note": {"type": S, "description": "Customisation exactly as the customer said it, e.g. 'less spicy, no onion'."},
        }),
    },
    {
        "name": "set_item_note",
        "description": "Add, change or clear the customisation of a dish already in the cart (spice level, no "
                       "onion, extra gravy...). Pass an empty note to clear it. The kitchen sees it on the order.",
        "parameters": _obj({**FOOD_REF, "note": {"type": S, "description": "Customisation exactly as the customer said it, e.g. 'less spicy, no onion'."},}, ["note"]),
    },
    {
        "name": "update_cart",
        "description": "Set the quantity of an item already in the cart to an exact number (0 removes it).",
        "parameters": _obj({**FOOD_REF, "quantity": {"type": I, "description": "New total quantity."},
                            "note": {"type": S, "description": "Optional new customisation for the dish."}}, ["quantity"]),
    },
    {
        "name": "remove_from_cart",
        "description": "Remove an item from the cart entirely.",
        "parameters": _obj(FOOD_REF),
    },
    {
        "name": "view_cart",
        "description": "Show the current cart: items, quantities, unit prices and subtotal.",
        "parameters": _obj(),
    },
    {
        "name": "clear_cart",
        "description": "Empty the whole cart. Two-step: call with confirm=false first, tell the customer, and "
                       "only after they explicitly agree in their next message call again with confirm=true.",
        "parameters": _obj({"confirm": {"type": B, "description": "True only after the customer explicitly confirmed."}}),
    },
    {
        "name": "calculate_bill",
        "description": "Calculate the itemised bill: subtotal, discount, tax, delivery charge and total. "
                       "Optionally apply or remove a coupon code.",
        "parameters": _obj({
            "coupon_code": {"type": S, "description": "Coupon code the customer mentioned."},
            "remove_coupon": {"type": B, "description": "Remove the currently applied coupon."},
        }),
    },
    {
        "name": "get_delivery_details",
        "description": "Get the delivery details already collected in this session and which required "
                       "fields (name, phone, address) are still missing.",
        "parameters": _obj(),
    },
    {
        "name": "set_delivery_details",
        "description": "Save delivery details the customer has provided. Pass only the fields they gave; "
                       "previously saved fields are kept.",
        "parameters": _obj({
            "name": {"type": S, "description": "Customer name."},
            "phone": {"type": S, "description": "Phone number."},
            "house_no": {"type": S, "description": "Door / house / flat / building number."},
            "street": {"type": S, "description": "Street or road name."},
            "pincode": {"type": S, "description": "6-digit PIN code exactly as the customer said it (never guess)."},
            "town": {"type": S, "description": "Town (or the nearest town for a village)."},
            "village": {"type": S, "description": "Village name, for rural addresses."},
            "address": {"type": S, "description": "Full delivery address, if they said it in one go."},
            "landmark": {"type": S, "description": "Nearby landmark."},
            "instructions": {"type": S, "description": "Delivery instructions."},
            "area": {"type": S, "description": "Delivery area / locality or 6-digit pincode (e.g. 'Tambaram', "
                                               "'641012'). Worked out from the address when possible."},
        }),
    },
    {
        "name": "set_order_type",
        "description": "Choose home delivery or takeaway (the customer collects it from one of our kitchens; no "
                       "delivery charge; only name and phone needed). For takeaway pass the branch or city.",
        "parameters": _obj({
            "order_type": {"type": S, "enum": ["delivery", "takeaway"], "description": "delivery or takeaway."},
            "branch": {"type": S, "description": "For takeaway: the city, branch or a nearby area they'll collect from."},
        }, ["order_type"]),
    },
    {
        "name": "get_recommendations",
        "description": "Popular / recommended dishes that are available right now. Use when the customer asks what's "
                       "good, what to order, or for suggestions.",
        "parameters": _obj({
            "food_type": {"type": S, "enum": ["veg", "non-veg"], "description": "Optional diet filter."},
            "category": {"type": S, "description": "Optional category, e.g. Biryani, Starters, Desserts."},
        }),
    },
    {
        "name": "edit_order",
        "description": "Change an order that's already placed (add, remove or change items) while the kitchen hasn't "
                       "started cooking it. Two-step: confirm=false first and tell the customer the order is reopened "
                       "and must be confirmed again with a new order id; confirm=true only after they agree in their "
                       "next message. Then change the cart and place_order again.",
        "parameters": _obj({
            "order_id": {"type": S, "description": "Order id to change."},
            "confirm": {"type": B, "description": "True only after explicit customer confirmation."},
        }, ["order_id"]),
    },
    {
        "name": "request_human_support",
        "description": "Hand the customer to a person: a complaint, a problem with a delivered order, an upset caller, "
                       "or something you can't do. Logs a call-back request for the team.",
        "parameters": _obj({
            "reason": {"type": S, "description": "One line on what the customer needs."},
            "order_id": {"type": S, "description": "Related order id, if any."},
        }, ["reason"]),
    },
    {
        "name": "restore_draft",
        "description": "Bring back the items this caller left in an earlier call that dropped (offered after "
                       "set_delivery_details shows unfinished_cart). Only after they say yes.",
        "parameters": _obj(),
    },
    {
        "name": "end_call",
        "description": "Hang up after your goodbye. Only when the customer is clearly finished (\"that's all\", "
                       "\"bye\", \"thanks, nothing else\") and nothing is waiting for their confirmation. Say a short, "
                       "warm goodbye in the same reply.",
        "parameters": _obj(),
    },
    {
        "name": "check_delivery_area",
        "description": "Check whether we deliver to an area or pincode, which branch serves it, the distance and "
                       "travel time. Saves the area for this order. Call it as soon as the customer says where "
                       "they are.",
        "parameters": _obj({"area": {"type": S, "description": "Area name or pincode the customer said."}}, ["area"]),
    },
    {
        "name": "get_shop_status",
        "description": "Whether our kitchen (the customer's branch, or all branches) is open right now, when it "
                       "closes or opens next, and the opening hours.",
        "parameters": _obj(),
    },
    {
        "name": "estimate_time",
        "description": "Work out when the current cart can be delivered to the saved area, with a breakdown "
                       "(cooking batches, kitchen queue, distance, travel). Returns an error explaining why if it "
                       "can't be done today (closed, too close to closing, needs advance booking).",
        "parameters": _obj(),
    },
    {
        "name": "schedule_delivery",
        "description": "Book the order for a later date and time (advance or bulk orders, or 'deliver at 7 pm'). "
                       "Validates opening hours, notice needed and kitchen capacity. Then use place_order as usual.",
        "parameters": _obj({
            "date": {"type": S, "description": "Delivery date as YYYY-MM-DD, or 'today' / 'tomorrow'."},
            "time": {"type": S, "description": "Delivery time, e.g. '13:00' or '1 pm'."},
        }, ["date", "time"]),
    },
    {
        "name": "clear_schedule",
        "description": "Remove a scheduled delivery time and go back to delivering as soon as possible.",
        "parameters": _obj(),
    },
    {
        "name": "place_order",
        "description": "Place the order. Two-step: first call with confirm=false — this validates the cart, "
                       "availability and delivery details and returns the final bill. Read the total and "
                       "address to the customer and ask for confirmation. Only when the customer explicitly "
                       "says yes in their NEXT message, call again with confirm=true.",
        "parameters": _obj({"confirm": {"type": B, "description": "True only after explicit customer confirmation."}}),
    },
    {
        "name": "track_order",
        "description": "Get the status of an order. Without order_id it returns the customer's most recent "
                       "active order.",
        "parameters": _obj({
            "order_id": {"type": S, "description": "Order id like ORD-261123-AB12C, if the customer gave one."},
            "phone": {"type": S, "description": "Phone number used for the order (needed for orders from another session)."},
        }),
    },
    {
        "name": "get_order_history",
        "description": "List the customer's previous orders. The customer is identified from the session "
                       "(set their phone with set_delivery_details first if not yet known).",
        "parameters": _obj(),
    },
    {
        "name": "cancel_order",
        "description": "Cancel an order (only possible while Pending/Confirmed). Two-step: call with "
                       "confirm=false first, ask the customer, then confirm=true after they explicitly agree "
                       "in their next message.",
        "parameters": _obj({
            "order_id": {"type": S, "description": "Order id to cancel."},
            "confirm": {"type": B, "description": "True only after explicit customer confirmation."},
        }, ["order_id"]),
    },
]

TOOL_NAMES = {t["name"] for t in TOOL_DECLARATIONS}
_ALLOWED_ARGS = {t["name"]: set(t["parameters"]["properties"]) for t in TOOL_DECLARATIONS}

CART_CHANGING_TOOLS = {"add_to_cart", "update_cart", "remove_from_cart", "clear_cart", "set_item_note", "restore_draft"}
_NUMBER_WORDS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
                 "fifteen sixteen seventeen eighteen nineteen twenty").split()


def _spoken_cart(cart: dict) -> str:
    if cart.get("is_empty"):
        return "Okay, nothing in your order now."
    items = ", ".join(
        f"{_NUMBER_WORDS[i['quantity']] if i['quantity'] < len(_NUMBER_WORDS) else i['quantity']} {i['food_name']}"
        + (f" ({i['note']})" if i.get("note") else "")
        for i in cart["items"]
    )
    subtotal = cart["subtotal"]
    return f"Okay, so that's {items} - {subtotal:g} rupees so far."


_FULL_ORDER_ID = re.compile(r"ORD-\d{6}-[A-Z0-9]{5}")
_SPOKEN_ORDER_ID = re.compile(r"ORD(\d{6})([A-Z0-9]{5})")
_PLACEHOLDER = re.compile(r"^\s*(\[.*\]|<.*>|\{.*\}|null|none|unknown|n/?a|not provided|-+|\?+)\s*$", re.IGNORECASE)


_EN_NUMBERS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve "
                                          "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty"
                                          .split())}
_EN_NUMBERS.update({"a": 1, "an": 1, "single": 1, "couple": 2})
_COUNT_FILLERS = {"plate", "plates", "packet", "packets", "parcel", "parcels", "nos", "no", "pieces", "piece", "x",
                  "full", "half", "more", "of", "the"}


def quantity_from_speech(food_name: str, text: str) -> int | None:
    """The number the caller said right before a dish: "2 chicken biryani", "two plates of chicken biryani",
    "rendu chicken biryani", "do chicken biryani". None if they didn't say one for this dish."""
    from app.agent.gemini_agent import AMBIGUOUS_NUMBER_WORDS, NUMBER_WORDS

    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    name = re.findall(r"[a-z0-9]+", food_name.lower())
    if not name or not words:
        return None
    for i in range(len(words)):
        if words[i:i + len(name)] != name:
            continue
        j = i - 1
        while j >= 0 and words[j] in _COUNT_FILLERS:
            j -= 1
        if j < 0:
            return None
        w = words[j]
        if w.isdigit():
            return int(w) if 0 < int(w) <= 5000 else None
        if w in _EN_NUMBERS and w != "zero":
            if w in ("a", "an") and words[j + 1:j + 2] == ["more"]:
                return None  # "a few more"... leave it to the model
            return _EN_NUMBERS[w]
        return NUMBER_WORDS.get(w) or AMBIGUOUS_NUMBER_WORDS.get(w)
    return None


def _is_placeholder(key: str, value) -> bool:
    """Template values a model sometimes fills in instead of real data: "[name]", "<phone>", "unknown"..."""
    if not isinstance(value, str):
        return False
    text = value.strip()
    return bool(_PLACEHOLDER.match(text)) or text.lower().strip("[]<>{} ") == key.lower()


SAME_TURN_NOTE = (
    "Not executed yet: confirmation must come from the customer in their next message. "
    "Present the details and ask them to confirm."
)


class ToolExecutor:
    """Executes tool calls for one session within one request."""

    def __init__(self, db: Session, session: AgentSession, previous_reply: str = "",
                 caller_said: list[str] | None = None):
        self.db = db
        self.session = session
        self.caller_said = caller_said or []  # this and recent caller messages (to recover spelled-out ids)
        self.previous_reply = previous_reply or ""  # what the assistant said last (to see read-backs)
        self.calls: list[dict] = []
        self.results: list[tuple[str, dict]] = []
        self._added_this_turn: set[int] = set()  # food_ids added during this user message
        self.placed_order_id: str | None = None
        self.end_call = False  # set by the end_call tool: the frontend hangs up after speaking the reply
        self._handlers: dict[str, Callable[..., dict]] = {
            "search_menu": self._search_menu,
            "get_menu": lambda: menu_service.get_menu(db),
            "check_availability": lambda food_id: menu_service.check_availability(db, food_id),
            "get_food_details": lambda food_id: menu_service.get_food_details(db, food_id, session.branch_id),
            "add_to_cart": self._add_to_cart,
            "update_cart": self._update_cart,
            "remove_from_cart": lambda food_id=None, food_name=None: cart_service.remove_from_cart(
                db, session, food_id=food_id, food_name=food_name),
            "view_cart": lambda: cart_service.view_cart(db, session),
            "clear_cart": self._clear_cart,
            "calculate_bill": lambda coupon_code=None, remove_coupon=False: billing_service.calculate_bill(
                db, session, coupon_code=coupon_code, remove_coupon=bool(remove_coupon)),
            "get_delivery_details": lambda: customer_service.get_delivery_details(session, db),
            "set_delivery_details": lambda **kw: customer_service.set_delivery_details(db, session, **kw),
            "check_delivery_area": lambda area: customer_service.check_area(db, session, area),
            "get_shop_status": self._shop_status,
            "estimate_time": lambda: order_service.estimate_time(db, session),
            "schedule_delivery": lambda date, time: order_service.schedule_delivery(
                db, session, kitchen_service.parse_local_datetime(date, time)),
            "clear_schedule": lambda: order_service.clear_schedule(db, session),
            "place_order": self._place_order,
            "track_order": lambda order_id=None, phone=None: order_service.track_order(
                db, session, order_id=self._spoken_order_id(order_id), phone=phone),
            "get_order_history": lambda: order_service.get_order_history(db, session),
            "cancel_order": self._cancel_order,
            "set_item_note": lambda note, food_id=None, food_name=None: cart_service.set_note(
                db, session, note, food_id=food_id, food_name=food_name),
            "set_order_type": lambda order_type, branch=None: customer_service.set_order_type(
                db, session, order_type, branch),
            "get_recommendations": lambda food_type=None, category=None: menu_service.recommendations(
                db, food_type=food_type, category=category),
            "edit_order": self._edit_order,
            "end_call": self._end_call,
            "restore_draft": lambda: customer_service.restore_draft(db, session),
            "request_human_support": lambda reason, order_id=None: support_service.request_human(
                db, session, reason, order_id),
        }

    # ------------------------------------------------------------ dispatch
    def execute(self, name: str, args: dict | None) -> dict:
        args = dict(args or {})
        if name not in TOOL_NAMES:
            result = {"ok": False, "error": "unknown_tool", "message": f"No tool named {name}."}
        else:
            clean = {k: v for k, v in args.items()
                     if k in _ALLOWED_ARGS[name] and v is not None and not _is_placeholder(k, v)}
            try:
                result = self._handlers[name](**clean)
            except ServiceError as exc:
                self.db.rollback()
                result = exc.to_dict()
            except TypeError as exc:
                self.db.rollback()
                result = {"ok": False, "error": "invalid_arguments", "message": str(exc)}
            except Exception:  # never leak internals to the model
                self.db.rollback()
                log.exception("Tool %s failed", name)
                result = {"ok": False, "error": "internal_error", "message": "The system hit an error. Apologise and try again."}
        result.pop("confirmation_token", None)  # tokens stay server-side
        if name in CART_CHANGING_TOOLS:
            # A ready-made, unambiguous sentence: small models misread raw numbers ("2 search results" -> "2 naans").
            result["cart_now"] = _spoken_cart(cart_service.view_cart(self.db, self.session))
        self.calls.append({"name": name, "args": args, "ok": result.get("ok", False)})
        self.results.append((name, result))  # kept so a fallback reply can say what actually happened
        log.info("tool %s(%s) -> ok=%s", name, args, result.get("ok"))
        return result

    # ------------------------------------------------------------ handlers
    def _search_menu(self, query: str, food_type: str | None = None, max_price: float | None = None) -> dict:
        return menu_service.search_menu(self.db, query, food_type=food_type, max_price=max_price)

    def _cart_quantity(self, food_id: int) -> int:
        items = cart_service.view_cart(self.db, self.session)["items"]
        return next((i["quantity"] for i in items if i["food_id"] == food_id), 0)

    def _large_quantity_check(self, item_id: int | None, total) -> dict | None:
        """Speech recognition hears "two" as "200" more often than people order 200: above a threshold the
        quantity must be read back and confirmed by the customer in their next message."""
        settings = get_settings()
        try:
            total = int(total)
        except (TypeError, ValueError):
            return None
        if item_id is None or total <= settings.large_quantity_confirm or total > settings.max_quantity_per_item:
            return None  # small, or invalid: let the service validate it
        fingerprint = f"{item_id}:{total}"
        if self._confirmable("large_quantity", fingerprint):
            session_service.clear_pending(self.session)
            return None
        if re.search(rf"(?<!\d){total}(?!\d)", self.previous_reply):
            return None  # the assistant already read this exact number back and the customer is answering it
        session_service.set_pending(self.session, "large_quantity", fingerprint)
        self.db.commit()
        name = menu_service.get_item(self.db, item_id).food_name
        return {"ok": False, "error": "confirm_quantity", "food_name": name, "total_quantity": total,
                "message": f"Not added yet. Read it back first: \"Just to confirm, {total} {name}?\" Only after the "
                           "customer clearly says yes in their next message, call this again with the same values."}

    def _add_to_cart(self, quantity: int = 1, food_id: int | None = None, food_name: str | None = None,
                     note: str | None = None) -> dict:
        # Guard: a model sometimes repeats add_to_cart for the same dish in one turn, silently doubling it.
        # One customer request = one add per dish (with the full quantity), so a repeat is refused.
        try:
            item_id = menu_service.resolve_food(self.db, food_id=food_id, food_name=food_name).food_id
        except ServiceError:
            item_id = None  # let the service raise its proper error (ambiguous name, unknown id...)
        if item_id is not None and item_id in self._added_this_turn:
            return {
                "ok": False, "error": "duplicate_add", "food_id": item_id,
                "quantity_in_cart": self._cart_quantity(item_id),
                "message": "Already added in this request; not added again. If the customer wants a different "
                           "total, use update_cart with that total. Report the quantity_in_cart.",
            }
        if item_id is not None and self.caller_said:
            # The caller's own number beats the model's ("do chicken biryani" = 2, even if the model sent 1).
            spoken = quantity_from_speech(menu_service.get_item(self.db, item_id).food_name, self.caller_said[-1])
            if spoken and spoken != quantity:
                log.info("quantity corrected from %s to %s (caller said it)", quantity, spoken)
                quantity = spoken
        if item_id is not None:
            try:
                check = self._large_quantity_check(item_id, self._cart_quantity(item_id) + int(quantity))
            except (TypeError, ValueError):
                check = None
            if check:
                return check
        result = cart_service.add_to_cart(self.db, self.session, quantity=quantity, food_id=food_id,
                                          food_name=food_name, note=note)
        if result.get("ok") and not self.session.fulfilment and not self.session.branch_id:
            result["next_step"] = ("Before anything else, ask: delivery or takeaway? For delivery, ask where and "
                                   "check it with set_delivery_details(area) - only Salem district is deliverable.")
        if result.get("ok"):
            self._added_this_turn.add(result["food_id"])
        return result

    def _update_cart(self, quantity: int, food_id: int | None = None, food_name: str | None = None,
                     note: str | None = None) -> dict:
        # Guard: "remove it" was sometimes turned into update_cart(<same quantity>), a no-op the model then
        # reported as done. Refuse no-op updates so the model has to pick the right action.
        # Guard: the model sometimes adds a dish and then "adjusts" it in the same turn, inventing a quantity
        # the customer never said. The add already used the customer's quantity, so refuse the change.
        if food_id is not None and food_id in self._added_this_turn:
            return {
                "ok": False, "error": "just_added", "food_id": food_id, "quantity_in_cart": self._cart_quantity(food_id),
                "message": "This dish was just added with the quantity the customer asked for; it was not changed. "
                           "Confirm the quantity_in_cart to the customer.",
            }
        if food_id is not None and quantity == self._cart_quantity(food_id) and quantity > 0 and note is None:
            return {
                "ok": False, "error": "no_change", "food_id": food_id, "quantity_in_cart": quantity,
                "message": "Nothing changed: the cart already has this quantity. If the customer wants the dish "
                           "removed, call remove_from_cart. If they want fewer, pass the new smaller total.",
            }
        target = food_id
        if target is None and food_name:
            try:
                target = menu_service.resolve_food(self.db, food_name=food_name).food_id
            except ServiceError:
                target = None
        if target is not None and quantity != self._cart_quantity(target):
            check = self._large_quantity_check(target, quantity)
            if check:
                return check
        return cart_service.update_cart(self.db, self.session, quantity=quantity, food_id=food_id, food_name=food_name,
                                        note=note)

    def _confirmable(self, action: str, fingerprint: str | None = None) -> dict | None:
        """Return the pending action if it may be executed now: it exists, was
        staged in an earlier user turn, and (optionally) matches the fingerprint."""
        pending = session_service.get_pending(self.session, action)
        if not pending or pending.get("turn", 0) >= (self.session.turn_count or 0):
            return None
        if fingerprint is not None and pending.get("fingerprint") != fingerprint:
            return None
        return pending

    def _place_order(self, confirm: bool = False) -> dict:
        if confirm:
            pending = self._confirmable("place_order")
            if pending:
                try:
                    result = order_service.place_order(self.db, self.session.session_id, pending["token"])
                except ConflictError as exc:
                    if exc.code in {"order_changed", "price_changed", "schedule_changed"}:
                        staged = order_service.prepare_order(self.db, self.session)
                        staged["message"] = exc.message + " " + SAME_TURN_NOTE
                        return staged
                    raise
                self.placed_order_id = result["order"]["order_id"]
                return result
        staged = order_service.prepare_order(self.db, self.session)
        if confirm:
            staged["note"] = SAME_TURN_NOTE
        return staged

    def _shop_status(self) -> dict:
        branches = list(self.db.scalars(select(Branch).where(Branch.active.is_(True))))
        if self.session.branch_id:
            branches = [b for b in branches if b.branch_id == self.session.branch_id] or branches
        return {"ok": True, "branches": [kitchen_service.shop_status(b) for b in branches]}

    def _cart_fingerprint(self) -> str:
        lines = sorted((l.food_id, l.quantity) for l in cart_service.cart_lines(self.db, self.session))
        return hashlib.sha256(json.dumps(lines).encode()).hexdigest()

    def _clear_cart(self, confirm: bool = False) -> dict:
        cart = cart_service.view_cart(self.db, self.session)
        if cart["is_empty"]:
            return {"ok": True, "message": "The cart is already empty."}
        fp = self._cart_fingerprint()
        if confirm and self._confirmable("clear_cart", fp):
            session_service.clear_pending(self.session)
            return cart_service.clear_cart(self.db, self.session)
        session_service.set_pending(self.session, "clear_cart", fp)
        self.db.commit()
        return {"ok": True, "status": "awaiting_confirmation", "cart": cart,
                "message": "Ask the customer to confirm emptying the cart." + (" " + SAME_TURN_NOTE if confirm else "")}

    def _spoken_order_id(self, order_id: str | None) -> str | None:
        """Small models drop the end of a spelled-out id ("O R D 2 6 1 1 2 7 I 2 S D 8" -> "ORD261127").
        If the id doesn't look complete, take the full one from what the caller actually said."""
        given = order_service.normalise_order_id(order_id)
        if _FULL_ORDER_ID.fullmatch(given or ""):
            return given
        for text in reversed(self.caller_said):
            m = _SPOKEN_ORDER_ID.search(re.sub(r"[^A-Z0-9]", "", text.upper()))
            if m:
                return f"ORD-{m.group(1)}-{m.group(2)}"
        return order_id

    def auto_capture_area(self, message: str) -> None:
        """If the caller names a Salem place and no delivery area is set yet, check and save it now, before the
        model replies (free models sometimes say "delivery to Hasthampatti, okay" without saving anything)."""
        if self.session.branch_id or customer_service.is_pickup(self.session) or not (message or "").strip():
            return
        from app.services import location_service

        try:
            location_service.resolve_area(self.db, message)
        except ServiceError:
            return  # not clearly a place (or not deliverable): the model asks / explains
        self.execute("set_delivery_details", {"area": message})

    def _end_call(self) -> dict:
        pending = (self.session.pending_action or {}).get("action")
        if pending and pending != "large_quantity":
            return {"ok": False, "error": "awaiting_confirmation", "pending": pending,
                    "message": "Something is still waiting for the customer's yes or no. Ask them about it before "
                               "hanging up (or confirm they want to drop it)."}
        self.end_call = True
        return {"ok": True, "message": "The call ends after your reply. Say a short, warm goodbye (mention the order "
                                       "id slowly if an order was placed in this call)."}

    def _edit_order(self, order_id: str, confirm: bool = False) -> dict:
        normalised = (order_id or "").strip().upper()
        if confirm:
            pending = self._confirmable("edit_order", normalised)
            if pending:
                return order_service.edit_order(self.db, self.session, normalised)
        staged = order_service.prepare_edit(self.db, self.session, normalised)
        if confirm:
            staged["note"] = SAME_TURN_NOTE
        return staged

    def _cancel_order(self, order_id: str, confirm: bool = False) -> dict:
        normalised = (order_id or "").strip().upper()
        if confirm:
            pending = self._confirmable("cancel_order", normalised)
            if pending:
                return order_service.cancel_order(self.db, self.session, normalised, pending["token"])
        staged = order_service.prepare_cancellation(self.db, self.session, normalised)
        if confirm:
            staged["note"] = SAME_TURN_NOTE
        return staged
