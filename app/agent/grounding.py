"""Last line of defence against invented facts, independent of the model.

Small / free models sometimes state things no tool said: a made-up order ("Your order has been placed. The order
ID is 123456."), a guessed delivery time ("about 45 minutes"), a price, or a whole imagined conversation glued
into one reply. Each duration, clock time and amount of money in a reply must match a value *of the same kind*
that the backend produced (live menu & state in the system prompt, tool results); sentences that don't are dropped."""
from __future__ import annotations

import re

# Sentence = text up to . ! or ? that is followed by a space or the end ("260.5 rupees" stays whole).
_SENTENCES = re.compile(r".+?(?:[.!?]+(?=\s|$)|$)\s*", re.DOTALL)
_ORDER_CLAIM = re.compile(r"\border\b[^.!?]{0,40}\b(has been|is|was)\s+(placed|confirmed|booked)\b|\border\s*(id|number)\b",
                          re.IGNORECASE)
_ORDER_ID = re.compile(r"\bORD-\d{6}-[A-Z0-9]{5}\b", re.IGNORECASE)
ORDER_TOOLS = {"place_order", "track_order", "get_order_history", "cancel_order", "edit_order"}

# --- how facts look in a reply
_DURATION = re.compile(r"\b(\d+)\s*(?:-\s*\d+\s*)?(?:minutes?|mins?|hours?|hrs?)\b", re.IGNORECASE)
# "7 pm", "1:25 PM", and any bare "1:25" (in Tamil/Hindi the am/pm word is often absent: "1:25 மணிக்கு").
_CLOCK = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(?:a\.?m\.?|p\.?m\.?)|\b(\d{1,2}):(\d{2})\b", re.IGNORECASE)
_CURRENCY = r"(?:rupees?|rs\b|ரூபாய்|ரூ|रुपये|रुपए|रुपया|रु)"  # English, Tamil, Hindi
_MONEY = re.compile(r"(?:₹|\brs\.?|\binr)\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*" + _CURRENCY, re.IGNORECASE)

# --- where the backend states them
_SRC_DURATION = [re.compile(r"\b(\d+)\s*(?:minutes?|mins?|hours?)\b", re.IGNORECASE),
                 re.compile(r'"[a-z_]*(?:minutes|_min)[a-z_]*"\s*:\s*(\d+)', re.IGNORECASE)]
_SRC_MONEY = [
    re.compile(r'"(?:price|unit_price|line_total|total_price|subtotal|total|total_amount|tax|delivery_charge|discount)"'
               r"\s*:\s*(\d+(?:\.\d+)?)"),
    re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:rupees?|rs\b)", re.IGNORECASE),
    re.compile(r"(?:₹|\brs\.?)\s*(\d[\d,]*(?:\.\d+)?)", re.IGNORECASE),
    re.compile(r"[A-Za-z)] (\d+(?:\.\d+)?) \((?:v|nv)\)"),  # compact menu line: "Chicken Biryani 280 (nv)"
    re.compile(r"(?:free from|orders? of|delivery)\s+(\d+)", re.IGNORECASE),
]


def _num(value: str) -> str:
    try:
        return f"{float(value.replace(',', '')):g}"
    except ValueError:
        return value


def _clock_key(hour: str, minute: str | None) -> str:
    return f"{int(hour)}:{minute}" if minute and minute != "00" else str(int(hour))


def _clock_of(m: re.Match) -> str:
    return _clock_key(m.group(1) or m.group(3), m.group(2) or m.group(4))


def _facts(sources: list[str]) -> tuple[set[str], set[str], set[str]]:
    durations, clocks, money = set(), set(), set()
    for text in sources:
        if not text:
            continue
        for rx in _SRC_DURATION:
            durations.update(_num(m.group(1)) for m in rx.finditer(text))
        clocks.update(_clock_of(m) for m in _CLOCK.finditer(text))
        for rx in _SRC_MONEY:
            money.update(_num(m.group(1)) for m in rx.finditer(text))
    return durations, clocks, money


def _backed(sentence: str, durations: set[str], clocks: set[str], money: set[str]) -> bool:
    if any(_num(m.group(1)) not in durations for m in _DURATION.finditer(sentence)):
        return False
    if any(_clock_of(m) not in clocks for m in _CLOCK.finditer(sentence)):
        return False
    return all(_num(m.group(1) or m.group(2)) in money for m in _MONEY.finditer(sentence))


def ground_reply(reply: str, sources: list[str], placed_order_id: str | None, tools_called: set[str]) -> tuple[str, list[str]]:
    """Return (safe reply, dropped sentences)."""
    text = (reply or "").strip()
    if not text:
        return text, []
    # A reply that answers several imaginary turns at once ("Your name?Sure...Thanks...") stops at its first question.
    if text.count("?") >= 2:
        text = text[: text.index("?") + 1]
    durations, clocks, money = _facts(sources)
    real_ids = {i.upper() for s in sources for i in _ORDER_ID.findall(s or "")}
    order_facts_allowed = bool(placed_order_id) or bool(tools_called & ORDER_TOOLS)
    kept, dropped = [], []
    for sentence in _SENTENCES.findall(text):
        if not sentence.strip():
            continue
        ids = [i.upper() for i in _ORDER_ID.findall(sentence)]
        fake_id = any(i not in real_ids for i in ids)
        # A claim about an order is fine when it names a real id the backend gave (e.g. active_orders), or
        # when an order tool ran this turn.
        fake_order = _ORDER_CLAIM.search(sentence) and not order_facts_allowed and not ids
        if fake_id or fake_order or not _backed(sentence, durations, clocks, money):
            dropped.append(sentence.strip())
        else:
            kept.append(sentence)
    return "".join(kept).strip(), dropped


def mentions_time(sentence: str) -> bool:
    return bool(_DURATION.search(sentence) or _CLOCK.search(sentence))


def mentions_money(sentence: str) -> bool:
    return bool(_MONEY.search(sentence))
