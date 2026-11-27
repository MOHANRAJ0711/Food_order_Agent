"""The conversational agent: Gemini decides, tools execute, Gemini responds."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from google.genai import types

from app.agent.gemini_client import LLMUnavailableError, generate_with_retry, get_client
from app.agent.history import HistoryStore, history_store
from app.agent.prompts import build_system_prompt
from app.agent.tools import TOOL_DECLARATIONS, ToolExecutor
from app.config import get_settings
from app.database import SessionLocal
from app.models import OrderStatus
from app.services import cart_service, session_service

log = logging.getLogger(__name__)

FALLBACK_REPLY = "Sorry, I didn't quite get that. Could you say it again?"
IGNORE_REPLY = re.compile(r"\W*ignore\W*", re.IGNORECASE)
MAX_MESSAGE_CHARS = 2000


SCRIPTS = {  # Unicode block -> language, for customers who write/speak in their own script
    "Tamil": re.compile(r"[஀-௿]"), "Hindi": re.compile(r"[ऀ-ॿ]"),
    "Telugu": re.compile(r"[ఀ-౿]"), "Kannada": re.compile(r"[ಀ-೿]"),
    "Malayalam": re.compile(r"[ഀ-ൿ]"),
}


LANGUAGE_CODES = {"ta": "Tamil", "hi": "Hindi", "te": "Telugu", "kn": "Kannada", "ml": "Malayalam", "en": "English"}


def language_name(code: str | None) -> str | None:
    """'ta-IN' -> 'Tamil'. Unknown / missing codes -> None (no preference)."""
    return LANGUAGE_CODES.get((code or "").split("-")[0].strip().lower())


# Number words in romanised Tamil / Hindi. Free models read "rendu chicken biryani" (= 2) as 1.
NUMBER_WORDS = {
    "onnu": 1, "oru": 1, "rendu": 2, "irandu": 2, "moonu": 3, "munu": 3, "naalu": 4, "nalu": 4, "anju": 5,
    "aaru": 6, "ezhu": 7, "ettu": 8, "onbadhu": 9, "pathu": 10, "paththu": 10,
    "ek": 1, "teen": 3, "chaar": 4, "paanch": 5, "panch": 5, "saat": 7, "aath": 8,
}
# Hindi words that are also common English words: only a quantity when a dish word follows.
AMBIGUOUS_NUMBER_WORDS = {"do": 2, "char": 4, "das": 10, "nau": 9}
_NOT_DISH = {"you", "not", "it", "we", "i", "they", "that", "this", "the", "a", "me", "my", "your", "u"}


def number_hints(message: str) -> str:
    """'rendu chicken biryani' -> a note that rendu = 2, so the quantity is never guessed."""
    words = re.findall(r"[a-z]+", (message or "").lower())
    found = []
    for i, w in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else ""
        if w in NUMBER_WORDS:
            found.append(f"{w} = {NUMBER_WORDS[w]}")
        elif w in AMBIGUOUS_NUMBER_WORDS and nxt and nxt not in _NOT_DISH and len(nxt) > 2:
            found.append(f"{w} = {AMBIGUOUS_NUMBER_WORDS[w]}")
    if not found:
        return ""
    return "\n\nNUMBERS: in their message " + ", ".join(dict.fromkeys(found)) + ". Use exactly these quantities."


def language_note(message: str, preferred: str | None = None) -> str:
    """Small models often drift back to English; tell them explicitly for this turn (plus any number words).
    What the customer actually used this turn wins over the language picked in settings."""
    return _language_line(message, preferred) + number_hints(message)


# Models copy examples far better than they follow "write in Tamil script": show them how a Salem receptionist
# sounds, in Tamil script, with the respectful forms.
SCRIPT_EXAMPLES = {
    "Tamil": 'Like: "சரி சார், டெலிவரியா டேக்அவேயா?" / "ரெண்டு சிக்கன் பிரியாணி, 560 ரூபாய். வேற ஏதாவது வேணுமா சார்?"',
    "Hindi": 'Examples: "जी सर, डिलीवरी या टेकअवे?" / "दो चिकन बिरयानी, 560 रुपये। और कुछ चाहिए?" Always आप, never तुम.',
}


def _language_line(message: str, preferred: str | None = None) -> str:
    for language, pattern in SCRIPTS.items():
        if pattern.search(message or ""):
            return (f"\n\nLANGUAGE: reply ONLY in {language} script (a {language} voice reads it aloud); dish "
                    "names in English. " + SCRIPT_EXAMPLES.get(language, ""))
    chosen = language_name(preferred)
    if chosen and chosen != "English":
        return (f"\n\nLANGUAGE: reply ONLY in {chosen} script (a {chosen} voice reads it aloud); dish names in "
                "English. " + SCRIPT_EXAMPLES.get(chosen, ""))
    return ""


# What the backend itself says when the model can't (busy / rate limited), in the caller's language.
# Tamil is written in Tamil script so the Tamil voice reads it naturally.
PHRASES = {
    "en": {
        "q_area": "Is it for delivery? Which area or town should we deliver to?",
        "q_name": "May I have your name, please?",
        "q_phone": "And your mobile number?",
        "q_address": "What's the door number and street?",
        "q_pincode": "And the PIN code, please?",
        "q_pickup_branch": "Which branch would you like to collect it from?",
        "village": "Which town is {village} nearest to?",
        "outside": "I'm sorry sir, we deliver only within Salem district, so delivery isn't available there. "
                   "Would you like to collect it from our Five Roads shop instead?",
        "out_of_area": "I'm sorry sir, {area} is outside our delivery area. Would you like takeaway instead?",
        "unknown_area": "Which area or nearest town is that, please?",
        "pin_mismatch": "PIN {pin} is for {areas}. Could you check your PIN code?",
        "pin_unverified": "Just to confirm, your PIN code is {pin_spaced}?",
        "active_order": "I can see your order {order_id} is {status}. Would you like to check it, or place a new order?",
        "draft": "You left some items in an earlier call. Shall I bring them back?",
        "order_status": "Your order {order_id} is {status}.",
        "order_eta": "Your order {order_id} is {status}, expected around {when}.",
        "order_not_found": "I couldn't find an order with that number and mobile number. Could you check both?",
        "cancelled": "Your order {order_id} is cancelled.",
        "reopened": "Order {order_id} is back in your cart so you can change it.",
        "handoff": "I've passed your request to our staff, and they will contact you.",
        "scheduled": "Delivery is booked for {when}.",
        "takeaway": "Okay sir, you'll collect it from our shop.",
        "delivery": "Okay sir, we'll deliver it.",
        "saved": "Okay sir, noted.",
        "confirm_order": "Your total is {total} rupees, delivered to {where}{when}. Shall I place the order?",
        "when_suffix": " around {when}",
        "cart": "Okay, so that's {items} - {subtotal} rupees so far.",
        "cart_empty": "Okay, nothing in your order now.",
        "placed": "Done sir, your order is placed. Your order number is {order_id}. Thank you for ordering with us!",
        "anything_else": "Anything else, sir?",
        "q_type": "Is it for delivery or takeaway, sir?",
        "unclear": "Sorry sir, the line wasn't clear. Could you say that once more?",
    },
    "ta": {
        "q_area": "டெலிவரியா சார்? எந்த ஏரியாவுக்கு அனுப்பணும்?",
        "q_name": "உங்க பேர் சொல்லுங்க சார்?",
        "q_phone": "உங்க மொபைல் நம்பர் சொல்லுங்க?",
        "q_address": "வீட்டு நம்பர், தெரு பேர் சொல்லுங்க?",
        "q_pincode": "பின்கோடு சொல்லுங்க சார்?",
        "q_pickup_branch": "எந்த கடையில வந்து வாங்கிக்கிறீங்க?",
        "village": "{village} எந்த ஊருக்கு பக்கத்துல இருக்கு சார்?",
        "outside": "மன்னிக்கணும் சார், சேலம் மாவட்டத்துக்குள்ள மட்டும் தான் டெலிவரி பண்றோம். ஃபைவ் ரோட்ஸ் கடையில "
                   "வந்து வாங்கிக்கலாமா?",
        "out_of_area": "மன்னிக்கணும் சார், {area} எங்க டெலிவரி ஏரியாவுக்கு வெளியே இருக்கு. டேக்அவேயா வாங்கிக்கலாமா?",
        "unknown_area": "அது எந்த ஏரியா சார், பக்கத்துல எந்த ஊர்?",
        "pin_mismatch": "பின்கோடு {pin} {areas}-க்கு உரியது சார். கொஞ்சம் சரிபாருங்க?",
        "pin_unverified": "உங்க பின்கோடு {pin_spaced} தானே சார்?",
        "active_order": "உங்க ஆர்டர் {order_id} இப்போ {status}. அதைப் பார்க்கணுமா, இல்ல புது ஆர்டர் போடணுமா?",
        "draft": "முன்னாடி கால்ல சில ஐட்டம் விட்டுட்டீங்க. அதைத் திரும்ப சேர்க்கட்டுமா?",
        "order_status": "உங்க ஆர்டர் {order_id} இப்போ {status}.",
        "order_eta": "உங்க ஆர்டர் {order_id} இப்போ {status}, சுமார் {when}க்கு வந்துடும்.",
        "order_not_found": "அந்த நம்பர், மொபைல் நம்பர்ல ஆர்டர் எதுவும் கிடைக்கல சார். ரெண்டையும் சரிபாருங்க?",
        "cancelled": "உங்க ஆர்டர் {order_id} கேன்சல் ஆயிடுச்சு சார்.",
        "reopened": "ஆர்டர் {order_id} மாத்துறதுக்கு கார்ட்ல திரும்ப வந்துடுச்சு.",
        "handoff": "உங்க கோரிக்கையை எங்க ஸ்டாஃப் கிட்ட சொல்லிட்டேன் சார், அவங்க உங்கள தொடர்பு கொள்வாங்க.",
        "scheduled": "டெலிவரி {when}க்கு புக் ஆயிடுச்சு.",
        "takeaway": "சரி சார், கடையில வந்து வாங்கிக்கிறீங்க.",
        "delivery": "சரி சார், டெலிவரி பண்றோம்.",
        "saved": "சரி சார், நோட் பண்ணிட்டேன்.",
        "confirm_order": "மொத்தம் {total} ரூபாய், {where}-க்கு{when} வந்துடும். ஆர்டர் போடலாமா சார்?",
        "when_suffix": " சுமார் {when}க்கு",
        "cart": "சரி, {items} - இதுவரை {subtotal} ரூபாய்.",
        "cart_empty": "சரி சார், இப்போ ஆர்டர்ல எதுவும் இல்ல.",
        "placed": "சரி சார், உங்க ஆர்டர் போட்டாச்சு. ஆர்டர் நம்பர் {order_id}. ரொம்ப நன்றி!",
        "anything_else": "வேற ஏதாவது வேணுமா சார்?",
        "q_type": "டெலிவரியா டேக்அவேயா சார்?",
        "unclear": "மன்னிக்கணும் சார், லைன் சரியா கேக்கல. இன்னொரு தடவை சொல்லுங்க?",
    },
}
NEXT_DETAIL_QUESTION = {k[2:]: v for k, v in PHRASES["en"].items() if k.startswith("q_")}  # kept for callers


def _phrase(language: str | None, key: str, **values) -> str:
    table = PHRASES.get((language or "en").split("-")[0].lower(), PHRASES["en"])
    return (table.get(key) or PHRASES["en"][key]).format(**values)


def _details_question(result: dict, language: str | None = None) -> str | None:
    """The one thing to ask after set_delivery_details, straight from its result."""
    t = lambda key, **v: _phrase(language, key, **v)  # noqa: E731
    area_error = result.get("area_error") or {}
    pin = result.get("pincode_check") or {}
    if area_error.get("error") == "village_needs_town":
        return t("village", village=area_error.get("village", "your village"))
    if area_error.get("error") == "outside_salem_district":
        return t("outside")
    if area_error.get("error") == "out_of_service_area":
        return t("out_of_area", area=area_error.get("area", "that area"))
    if area_error.get("error") in ("area_not_recognised", "ambiguous_area"):
        return t("unknown_area")
    if pin.get("status") == "pin_mismatch":
        return t("pin_mismatch", pin=pin["pincode"], areas=", ".join(pin.get("pin_areas", [])))
    if pin.get("status") == "unverified_pin":
        return t("pin_unverified", pin_spaced=" ".join(pin["pincode"]))
    if result.get("active_orders"):
        o = result["active_orders"][0]
        return t("active_order", order_id=o["order_id"], status=o["status"].lower())
    if result.get("unfinished_cart"):
        return t("draft")
    missing = result.get("missing_required_fields") or []
    if "area" in (result.get("saved_fields") or []) and "address" in missing:
        # Spec: a landmark / area alone isn't an address - get the door number and street next.
        return t("q_address")
    return t(f"q_{missing[0]}") if missing and f"q_{missing[0]}" in PHRASES["en"] else None


@dataclass
class AgentReply:
    reply: str
    session_id: str
    tool_calls: list[dict] = field(default_factory=list)
    cart: dict | None = None
    order_id: str | None = None
    awaiting_confirmation: str | None = None
    end_call: bool = False  # the agent said goodbye: hang up after speaking the reply
    ignored: bool = False  # the words weren't meant for the assistant (background talk): nothing to say


class FoodOrderAgent:
    def __init__(self, client: Any | None = None, store: HistoryStore | None = None):
        self._client = client
        self.store = store or history_store
        self.settings = get_settings()
        self.tools = [types.Tool(function_declarations=[types.FunctionDeclaration(**d) for d in TOOL_DECLARATIONS])]

    @property
    def client(self):
        if self._client is None:
            self._client = get_client()
        return self._client

    def _config(self, system_prompt: str) -> types.GenerateContentConfig:
        return types.GenerateContentConfig(
            system_instruction=system_prompt,
            tools=self.tools,
            temperature=self.settings.gemini_temperature,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            thinking_config=(types.ThinkingConfig(thinking_level=self.settings.gemini_thinking_level)
                             if self.settings.gemini_thinking_level else None),
        )

    def chat(self, session_id: str, message: str, language: str | None = None) -> AgentReply:
        message = (message or "").strip()
        if not message:
            return AgentReply(reply="I'm listening. What would you like to order?", session_id=session_id)
        message = message[:MAX_MESSAGE_CHARS]
        log.info("turn session=%s… user=%r", session_id[:8], message[:200])  # makes tool calls traceable to what was said

        with self.store.lock_for(session_id):  # serialise turns of the same session
            with SessionLocal() as db:
                session = session_service.get_or_create_session(db, session_id)
                session_service.begin_turn(db, session)
                db.commit()

                history = self.store.get(session_id)
                turn: list[types.Content] = [types.Content(role="user", parts=[types.Part(text=message)])]
                previous_reply = next(
                    ("".join(p.text or "" for p in c.parts or []) for c in reversed(history) if c.role == "model"
                     and any(p.text for p in c.parts or [])), "")
                caller_said = ["".join(p.text or "" for p in c.parts or []) for c in history
                               if c.role == "user" and any(p.text for p in c.parts or [])][-3:] + [message]
                executor = ToolExecutor(db, session, previous_reply=previous_reply, caller_said=caller_said)
                reply_text = ""

                executor.auto_capture_area(message)
                for _ in range(self.settings.agent_max_tool_rounds):
                    # Rebuild the prompt each round so the state snapshot stays fresh.
                    config = self._config(build_system_prompt(db, session) + language_note(message, language))
                    try:
                        response = generate_with_retry(
                            self.client, model=self.settings.gemini_model, contents=history + turn, config=config
                        )
                    except LLMUnavailableError:
                        if not executor.calls:
                            raise  # nothing happened yet: an error is honest and a retry is safe
                        # Tools already changed things. An error now would make the customer repeat themselves and
                        # double the cart, so answer with what actually happened instead.
                        reply_text = self._fallback_after_tools(db, session, executor, language)
                        turn.append(types.Content(role="model", parts=[types.Part(text=reply_text)]))
                        break
                    candidate = (response.candidates or [None])[0]
                    content = getattr(candidate, "content", None)
                    if content is None or not content.parts:
                        log.warning("Empty/blocked response: %s", getattr(candidate, "finish_reason", None))
                        break
                    turn.append(content)

                    calls = [p.function_call for p in content.parts if p.function_call]
                    if not calls:
                        reply_text = "".join(p.text for p in content.parts if p.text and not p.thought).strip()
                        break

                    responses = []
                    for call in calls:
                        result = executor.execute(call.name, dict(call.args or {}))
                        responses.append(
                            types.Part(function_response=types.FunctionResponse(
                                id=call.id, name=call.name, response=result))
                        )
                    turn.append(types.Content(role="user", parts=responses))
                else:
                    log.warning("Tool round limit reached for session %s", session_id)

                if IGNORE_REPLY.fullmatch(reply_text) and not executor.calls:
                    # Background talk picked up by the always-on mic: stay silent and keep it out of the history.
                    log.info("turn session=%s… ignored as not addressed to the assistant", session_id[:8])
                    return AgentReply(reply="", session_id=session_id, ignored=True,
                                      cart=cart_service.view_cart(db, session))

                if not reply_text:
                    reply_text = FALLBACK_REPLY
                    # Close the turn with a model message so history stays well-formed.
                    turn.append(types.Content(role="model", parts=[types.Part(text=reply_text)]))

                self.store.save(session_id, history + turn, self.settings.agent_history_limit)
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

    @staticmethod
    def _cart_turn_reply(db, session, executor: ToolExecutor, language: str | None = None) -> str:
        """Backend reply for a plain "add / change dishes" turn: the cart said back, then the next step."""
        t = lambda key, **v: _phrase(language, key, **v)  # noqa: E731
        cart = cart_service.view_cart(db, session)
        if cart["is_empty"]:
            return f"{t('cart_empty')} {t('anything_else')}"
        items = ", ".join(f"{i['quantity']} {i['food_name']}" + (f" ({i['note']})" if i.get("note") else "")
                          for i in cart["items"])
        nxt = t("q_type") if not session.fulfilment and not session.branch_id else t("anything_else")
        subtotal = f"{cart['subtotal']:g}"
        return f"{t('cart', items=items, subtotal=subtotal)} {nxt}"

    @staticmethod
    def _fallback_after_tools(db, session, executor: ToolExecutor, language: str | None = None) -> str:
        """The model couldn't answer, so speak from what the backend actually said this turn - what was done, and
        the one question that matters next (a PIN mismatch, a village's town, the next missing detail...) - in
        the caller's language."""
        from app.agent.tools import CART_CHANGING_TOOLS

        t = lambda key, **v: _phrase(language, key, **v)  # noqa: E731
        if executor.placed_order_id:
            return t("placed", order_id=executor.placed_order_id)
        done: list[str] = []
        question: str | None = None
        for name, result in executor.results:
            ok = result.get("ok")
            order = result.get("order") or {}
            if name == "track_order":
                if ok and order:
                    when = order.get("estimated_delivery_time")
                    status = order["status"].lower()
                    if when and order.get("status") in OrderStatus.ACTIVE:
                        done.append(t("order_eta", order_id=order["order_id"], status=status, when=when))
                    else:
                        done.append(t("order_status", order_id=order["order_id"], status=status))
                elif result.get("error") == "order_not_found":
                    question = t("order_not_found")
            elif not ok and name != "set_delivery_details":
                continue
            elif name == "cancel_order" and order.get("status") == "Cancelled":
                done.append(t("cancelled", order_id=order["order_id"]))
            elif name == "edit_order" and result.get("reopened_order_id"):
                done.append(t("reopened", order_id=result["reopened_order_id"]))
            elif name == "request_human_support":
                done.append(t("handoff"))
            elif name == "schedule_delivery":
                done.append(t("scheduled", when=result["timing"]["delivery_time"]))
            elif name == "set_order_type":
                done.append(t("takeaway" if result.get("order_type") == "takeaway" else "delivery"))
            elif name == "set_delivery_details":
                question = _details_question(result, language) or question
                if ok and not question:
                    done.append(t("saved"))
            elif name == "place_order" and result.get("status") == "awaiting_confirmation":
                bill, timing = result.get("bill") or {}, result.get("timing") or {}
                where = (result.get("delivery_details") or {}).get("address") or "your address"
                when = t("when_suffix", when=timing["delivery_time"]) if timing.get("delivery_time") else ""
                question = t("confirm_order", total=f"{bill.get('total_amount', 0):g}", where=where, when=when)
        if any(c["name"] in CART_CHANGING_TOOLS and c["ok"] for c in executor.calls):
            cart = cart_service.view_cart(db, session)
            if cart["is_empty"]:
                done.append(t("cart_empty"))
            else:
                items = ", ".join(f"{i['quantity']} {i['food_name']}" + (f" ({i['note']})" if i.get("note") else "")
                                  for i in cart["items"])
                done.append(t("cart", items=items, subtotal=f"{cart['subtotal']:g}"))
        if done or question:
            text = " ".join(dict.fromkeys(done))
            return f"{text} {question or t('anything_else')}".replace("  ", " ").strip()
        return t("unclear")

    def reset(self, session_id: str) -> None:
        self.store.reset(session_id)


_agent = None


def get_agent():
    """The agent for LLM_PROVIDER: Gemini, or any OpenAI-compatible provider (Groq, Ollama...)."""
    global _agent
    if _agent is None:
        if get_settings().llm_provider == "gemini":
            _agent = FoodOrderAgent()
        else:
            from app.agent.openai_agent import OpenAICompatAgent  # local import: it imports this module

            _agent = OpenAICompatAgent()
    return _agent


__all__ = ["FoodOrderAgent", "AgentReply", "get_agent", "LLMUnavailableError"]
