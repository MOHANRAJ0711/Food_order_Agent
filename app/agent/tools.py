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
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.models import AgentSession
from app.services import (
    billing_service,
    cart_service,
    customer_service,
    menu_service,
    order_service,
    session_service,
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
        }),
    },
    {
        "name": "update_cart",
        "description": "Set the quantity of an item already in the cart to an exact number (0 removes it).",
        "parameters": _obj({**FOOD_REF, "quantity": {"type": I, "description": "New total quantity."}}, ["quantity"]),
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
            "address": {"type": S, "description": "Full delivery address."},
            "landmark": {"type": S, "description": "Nearby landmark."},
            "instructions": {"type": S, "description": "Delivery instructions."},
        }),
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

CART_CHANGING_TOOLS = {"add_to_cart", "update_cart", "remove_from_cart", "clear_cart"}
_NUMBER_WORDS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
                 "fifteen sixteen seventeen eighteen nineteen twenty").split()


def _spoken_cart(cart: dict) -> str:
    if cart.get("is_empty"):
        return "The cart is now empty."
    items = ", ".join(
        f"{_NUMBER_WORDS[i['quantity']] if i['quantity'] < len(_NUMBER_WORDS) else i['quantity']} {i['food_name']}"
        for i in cart["items"]
    )
    subtotal = cart["subtotal"]
    return f"The cart now has exactly: {items}. Subtotal {subtotal:g} rupees."


SAME_TURN_NOTE = (
    "Not executed yet: confirmation must come from the customer in their next message. "
    "Present the details and ask them to confirm."
)


class ToolExecutor:
    """Executes tool calls for one session within one request."""

    def __init__(self, db: Session, session: AgentSession):
        self.db = db
        self.session = session
        self.calls: list[dict] = []
        self._added_this_turn: set[int] = set()  # food_ids added during this user message
        self.placed_order_id: str | None = None
        self._handlers: dict[str, Callable[..., dict]] = {
            "search_menu": self._search_menu,
            "get_menu": lambda: menu_service.get_menu(db),
            "check_availability": lambda food_id: menu_service.check_availability(db, food_id),
            "get_food_details": lambda food_id: menu_service.get_food_details(db, food_id),
            "add_to_cart": self._add_to_cart,
            "update_cart": self._update_cart,
            "remove_from_cart": lambda food_id=None, food_name=None: cart_service.remove_from_cart(
                db, session, food_id=food_id, food_name=food_name),
            "view_cart": lambda: cart_service.view_cart(db, session),
            "clear_cart": self._clear_cart,
            "calculate_bill": lambda coupon_code=None, remove_coupon=False: billing_service.calculate_bill(
                db, session, coupon_code=coupon_code, remove_coupon=bool(remove_coupon)),
            "get_delivery_details": lambda: customer_service.get_delivery_details(session),
            "set_delivery_details": lambda **kw: customer_service.set_delivery_details(db, session, **kw),
            "place_order": self._place_order,
            "track_order": lambda order_id=None, phone=None: order_service.track_order(
                db, session, order_id=order_id, phone=phone),
            "get_order_history": lambda: order_service.get_order_history(db, session),
            "cancel_order": self._cancel_order,
        }

    # ------------------------------------------------------------ dispatch
    def execute(self, name: str, args: dict | None) -> dict:
        args = dict(args or {})
        if name not in TOOL_NAMES:
            result = {"ok": False, "error": "unknown_tool", "message": f"No tool named {name}."}
        else:
            clean = {k: v for k, v in args.items() if k in _ALLOWED_ARGS[name] and v is not None}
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
        log.info("tool %s(%s) -> ok=%s", name, args, result.get("ok"))
        return result

    # ------------------------------------------------------------ handlers
    def _search_menu(self, query: str, food_type: str | None = None, max_price: float | None = None) -> dict:
        return menu_service.search_menu(self.db, query, food_type=food_type, max_price=max_price)

    def _cart_quantity(self, food_id: int) -> int:
        items = cart_service.view_cart(self.db, self.session)["items"]
        return next((i["quantity"] for i in items if i["food_id"] == food_id), 0)

    def _add_to_cart(self, quantity: int = 1, food_id: int | None = None, food_name: str | None = None) -> dict:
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
        result = cart_service.add_to_cart(self.db, self.session, quantity=quantity, food_id=food_id, food_name=food_name)
        if result.get("ok"):
            self._added_this_turn.add(result["food_id"])
        return result

    def _update_cart(self, quantity: int, food_id: int | None = None, food_name: str | None = None) -> dict:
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
        if food_id is not None and quantity == self._cart_quantity(food_id) and quantity > 0:
            return {
                "ok": False, "error": "no_change", "food_id": food_id, "quantity_in_cart": quantity,
                "message": "Nothing changed: the cart already has this quantity. If the customer wants the dish "
                           "removed, call remove_from_cart. If they want fewer, pass the new smaller total.",
            }
        return cart_service.update_cart(self.db, self.session, quantity=quantity, food_id=food_id, food_name=food_name)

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
                    if exc.code in {"order_changed", "price_changed"}:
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
