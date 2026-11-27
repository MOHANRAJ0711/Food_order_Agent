"""The conversational agent on any OpenAI-compatible provider (Groq, Ollama, OpenAI...).

Same contract as the Gemini agent: the model only picks tools and words; prices, cart,
times and orders come from the services through ToolExecutor, with the same guards."""
from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.agent import openai_compat
from app.agent.gemini_agent import (
    FALLBACK_REPLY,
    IGNORE_REPLY,
    MAX_MESSAGE_CHARS,
    AgentReply,
    FoodOrderAgent,
    language_note,
)
from app.agent.gemini_client import LLMUnavailableError
from app.agent.grounding import ground_reply, mentions_money, mentions_time
from app.agent.history import HistoryStore, compact_history, history_store
from app.agent.prompts import build_system_prompt
from app.agent.tools import TOOL_DECLARATIONS, ToolExecutor
from app.config import get_settings
from app.database import SessionLocal
from app.services import billing_service, cart_service, session_service

log = logging.getLogger(__name__)


def _json_schema(schema: Any) -> Any:
    """Gemini-style declaration ("STRING", "OBJECT"...) -> standard JSON Schema."""
    if isinstance(schema, dict):
        out = {k: _json_schema(v) for k, v in schema.items()}
        if isinstance(out.get("type"), str):
            out["type"] = out["type"].lower()
        return out
    if isinstance(schema, list):
        return [_json_schema(v) for v in schema]
    return schema


OPENAI_TOOLS = [
    {"type": "function", "function": {"name": t["name"], "description": t["description"],
                                      "parameters": _json_schema(t["parameters"])}}
    for t in TOOL_DECLARATIONS
]
# Lite mode (small per-minute token budgets): the 15 tools a phone order really needs, with short descriptions.
# Rarer actions map onto these (remove = update_cart 0; area via set_delivery_details; menu & prices are in the
# prompt). The executor and every backend check are unchanged.
_S, _I, _B = {"type": "string"}, {"type": "integer"}, {"type": "boolean"}
_FOOD = {"food_name": _S, "food_id": _I}


def _lite(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
    params = {"type": "object", "properties": properties or {}}
    if required:
        params["required"] = required
    return {"type": "function", "function": {"name": name, "description": description, "parameters": params}}


LITE_TOOLS = [  # short descriptions, no per-field text: every word here is sent with every request
    _lite("add_to_cart", "Add a dish, exact quantity said.", {**_FOOD, "quantity": _I, "note": _S}),
    _lite("update_cart", "Set a dish's quantity (0 removes).", {**_FOOD, "quantity": _I, "note": _S}, ["quantity"]),
    _lite("set_delivery_details", "Save what the caller said.",
          {"name": _S, "phone": _S, "house_no": _S, "street": _S, "area": _S, "town": _S, "village": _S,
           "pincode": _S, "landmark": _S}),
    _lite("set_order_type", "delivery or takeaway.", {"order_type": {"type": "string", "enum": ["delivery", "takeaway"]},
                                                       "branch": _S}, ["order_type"]),
    _lite("estimate_time", "Delivery time for the cart."),
    _lite("calculate_bill", "Bill; optional coupon.", {"coupon_code": _S}),
    _lite("place_order", "Two-step: confirm=false, then true after their yes.", {"confirm": _B}),
    _lite("schedule_delivery", "Book a later date/time.", {"date": _S, "time": _S}, ["date", "time"]),
    _lite("track_order", "Order status (id + mobile).", {"order_id": _S, "phone": _S}),
    _lite("cancel_order", "Two-step cancel.", {"order_id": _S, "confirm": _B}, ["order_id"]),
    _lite("restore_draft", "Bring back items from their dropped call."),
    _lite("request_human_support", "Pass the caller to staff.", {"reason": _S}, ["reason"]),
    _lite("end_call", "Hang up after your goodbye."),
]
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)  # some open models (Qwen) inline their reasoning
LITE_TOOL_RESULT_CHARS = 1200  # tool results beyond this are cut (lists of search results, long bills)
# Bulky fields the model doesn't need (the same facts are in cart_now / STATE).
_SLIM_DROP = {"cart", "details", "customer_linked", "saved_fields", "delivery_from", "pickup_from", "image_url",
              "description", "category", "available", "food_type", "items_that_fit_details"}


def _slim(value):
    """Tool result without nulls, empties and bulky duplicates: fewer tokens, same facts."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in _SLIM_DROP and not (k == "cart" and "cart_now" not in value):
                continue
            v = _slim(v)
            if v not in (None, "", [], {}):
                out[k] = v
        return out
    if isinstance(value, list):
        return [_slim(v) for v in value]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


# Section headings (at the start of a line, so a rule that merely mentions "BUSINESS INFO" doesn't count).
_LIVE_MARKERS = ("\n- Cash/UPI on delivery", "\nPAYMENT AND DEALS:", "\nBUSINESS INFO (", "\nMENU (", "\nSTATE (live", "\nCURRENT SESSION STATE")


def _live_part(system: str) -> str:
    """The data sections of the system prompt (prices, hours, cart, quotes), without the rules' examples."""
    starts = [i for i in (system.find(m) for m in _LIVE_MARKERS) if i >= 0]
    return system[min(starts):] if starts else ""


_FACT_TEMPLATES = {  # the real value, said in the caller's language, replacing a dropped invented one
    "en": {"time": "It should reach you around {}.", "pickup": "It should be ready for pickup around {}.",
           "total": "The total comes to {} rupees."},
    "ta": {"time": "சுமார் {} க்கு உங்களிடம் வந்து சேரும்.", "pickup": "சுமார் {} க்கு எடுத்துக்கொள்ள தயாராக இருக்கும்.",
           "total": "மொத்தம் {} ரூபாய்."},
    "hi": {"time": "यह लगभग {} तक पहुँच जाएगा।", "pickup": "यह लगभग {} तक पिकअप के लिए तैयार होगा।",
           "total": "कुल {} रुपये होंगे।"},
}


def _fact_sentence(kind: str, language: str | None, pickup: bool, value: str) -> str:
    table = _FACT_TEMPLATES.get((language or "en").split("-")[0].lower(), _FACT_TEMPLATES["en"])
    return table["pickup" if kind == "time" and pickup else kind].format(value)


_CART_TOOLS = {"add_to_cart", "update_cart"}


def _simple_cart_turn(calls: list[dict], executor: ToolExecutor) -> bool:
    """True when this round only added / changed dishes, all succeeded, and nothing needs explaining
    (no capacity warning, no quantity read-back, no reply text from the model)."""
    names = [(c.get("function") or {}).get("name") for c in calls]
    if not names or any(n not in _CART_TOOLS for n in names):
        return False
    recent = executor.results[-len(names):]
    return all(r.get("ok") and not r.get("capacity_note") for _, r in recent)


def _compact(content: str, limit: int) -> str:
    return content if len(content) <= limit else content[:limit] + '..."}'


def _clean_reply(text: str | None) -> str:
    return _THINK.sub("", text or "").strip()


def _parse_args(raw: Any) -> dict | None:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else None
    except (TypeError, ValueError):
        return None


class OpenAICompatAgent:
    def __init__(self, completion=None, store: HistoryStore | None = None):
        self.complete = completion or openai_compat.chat_completion  # injectable for tests
        self.store = store or history_store
        self.settings = get_settings()
        self.lite = self.settings.prompt_profile == "lite"
        self.tools = LITE_TOOLS if self.lite else OPENAI_TOOLS
        # history budget: HISTORY_TOKEN_BUDGET, else ~700 tokens in lite mode / ~3000 with the full prompt
        self.history_budget = self.settings.history_token_budget or (700 if self.lite else 3000)

    def chat(self, session_id: str, message: str, language: str | None = None) -> AgentReply:
        message = (message or "").strip()
        if not message:
            return AgentReply(reply="I'm listening. What would you like to order?", session_id=session_id)
        message = message[:MAX_MESSAGE_CHARS]
        log.info("turn session=%s… user=%r", session_id[:8], message[:200])

        with self.store.lock_for(session_id):
            with SessionLocal() as db:
                session = session_service.get_or_create_session(db, session_id)
                session_service.begin_turn(db, session)
                db.commit()

                history = compact_history(self.store.get(session_id), self.history_budget,
                                          self.settings.history_full_turns)
                previous_reply = next((m.get("content") or "" for m in reversed(history)
                                       if m.get("role") == "assistant" and m.get("content")), "")
                turn: list[dict] = [{"role": "user", "content": message}]
                caller_said = [m.get("content") or "" for m in history if m.get("role") == "user"][-3:] + [message]
                executor = ToolExecutor(db, session, previous_reply=previous_reply, caller_said=caller_said)
                reply_text = ""
                system = ""
                from_backend = False

                executor.auto_capture_area(message)
                for _ in range(self.settings.agent_max_tool_rounds):
                    system = build_system_prompt(db, session, lite=self.lite) + language_note(message, language)
                    try:
                        data = self.complete([{"role": "system", "content": system}] + history + turn, self.tools)
                    except LLMUnavailableError:
                        if not executor.calls:
                            raise  # nothing changed yet: an honest error, and a retry is safe
                        reply_text = FoodOrderAgent._fallback_after_tools(db, session, executor, language)
                        from_backend = True  # built from tool results: nothing to fact-check
                        turn.append({"role": "assistant", "content": reply_text})
                        break
                    msg = (data.get("choices") or [{}])[0].get("message") or {}
                    calls = msg.get("tool_calls") or []
                    if not calls:
                        reply_text = _clean_reply(msg.get("content"))
                        turn.append({"role": "assistant", "content": reply_text or FALLBACK_REPLY})
                        break
                    turn.append({"role": "assistant", "content": _clean_reply(msg.get("content")) or None,
                                 "tool_calls": calls})
                    for call in calls:
                        fn = call.get("function") or {}
                        args = _parse_args(fn.get("arguments"))
                        if args is None:
                            result = {"ok": False, "error": "invalid_arguments",
                                      "message": "Arguments were not valid JSON; call the tool again."}
                        else:
                            result = executor.execute(fn.get("name") or "", args)
                        if self.lite:
                            content = _compact(json.dumps(_slim(result), default=str, ensure_ascii=False,
                                                          separators=(",", ":")), LITE_TOOL_RESULT_CHARS)
                        else:
                            content = json.dumps(result, default=str, ensure_ascii=False)
                        turn.append({"role": "tool", "tool_call_id": call.get("id"), "content": content})
                    if self.lite and _simple_cart_turn(calls, executor):
                        # The commonest turn ("two chicken biryani"): the backend says the cart back and asks the
                        # next step itself, saving a whole second request (about half the tokens of the turn).
                        reply_text = FoodOrderAgent._cart_turn_reply(db, session, executor, language)
                        from_backend = True
                        turn.append({"role": "assistant", "content": reply_text})
                        break
                else:
                    log.warning("Tool round limit reached for session %s", session_id)

                if reply_text and not from_backend and not IGNORE_REPLY.fullmatch(reply_text):
                    # Evidence = live data only (menu, state, business info, tool results), never the example
                    # sentences in the rules ("about 45 minutes"), which would otherwise vouch for invented times.
                    live = _live_part(system)
                    earlier = history + (turn[:-1] if turn and turn[-1].get("role") == "assistant" else turn)
                    sources = [live] + [str(m.get("content") or "") for m in earlier  # never the reply itself
                                        if m.get("role") in ("tool", "assistant")]
                    safe, dropped = ground_reply(reply_text, sources, executor.placed_order_id,
                                                 {c["name"] for c in executor.calls})
                    if dropped:
                        log.warning("Dropped unbacked claims for session %s: %s", session_id[:8], dropped)
                        # Say the real fact instead of the invented one, straight from the backend.
                        facts = []
                        db.refresh(session)
                        if any(mentions_time(d) for d in dropped) and session.last_quote:
                            when = session.last_quote.get("delivery_time")
                            facts.append(_fact_sentence("time", language, session.fulfilment == "pickup", when))
                        if any(mentions_money(d) for d in dropped):
                            bill = billing_service.calculate_bill(db, session)
                            if not bill.get("is_empty"):
                                facts.append(_fact_sentence("total", language, False, f"{bill['total_amount']:g}"))
                        safe = " ".join(facts + ([safe] if safe else [])).strip()
                        safe = safe or FoodOrderAgent._fallback_after_tools(db, session, executor, language)
                        reply_text = safe
                        if turn and turn[-1].get("role") == "assistant" and not turn[-1].get("tool_calls"):
                            turn[-1]["content"] = safe

                if IGNORE_REPLY.fullmatch(reply_text) and not executor.calls:
                    log.info("turn session=%s… ignored as not addressed to the assistant", session_id[:8])
                    return AgentReply(reply="", session_id=session_id, ignored=True,
                                      cart=cart_service.view_cart(db, session))

                if not reply_text:
                    reply_text = FALLBACK_REPLY
                    if turn[-1].get("role") != "assistant" or turn[-1].get("tool_calls"):
                        turn.append({"role": "assistant", "content": reply_text})

                if self.lite:  # older tool results are only context now: keep them short
                    for m in turn:
                        if m.get("role") == "tool":
                            m["content"] = _compact(m["content"], 220)
                # stored already compacted: memory stays small and the next turn starts from a tidy history
                self.store.save(session_id, compact_history(history + turn, self.history_budget,
                                                            self.settings.history_full_turns),
                                self.settings.agent_history_limit)
                db.refresh(session)
                pending = (session.pending_action or {}).get("action")
                return AgentReply(
                    reply=reply_text,
                    session_id=session_id,
                    tool_calls=executor.calls,
                    cart=cart_service.view_cart(db, session),
                    order_id=executor.placed_order_id,
                    awaiting_confirmation=pending,
                    end_call=executor.end_call,
                )

    def reset(self, session_id: str) -> None:
        self.store.reset(session_id)
