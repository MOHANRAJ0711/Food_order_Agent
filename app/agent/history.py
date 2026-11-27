"""In-memory conversation history per session (LRU + TTL).

Cart, delivery details and orders live in the database, so a lost history
(e.g. server restart) only loses conversational nuance, never state — the
system prompt re-injects the live session snapshot every turn."""
from __future__ import annotations

import threading
import time
from collections import OrderedDict

from google.genai import types


class HistoryStore:
    def __init__(self, max_sessions: int = 2000, ttl_seconds: int = 6 * 3600):
        self._data: OrderedDict[str, tuple[float, list[types.Content]]] = OrderedDict()
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self.max_sessions = max_sessions
        self.ttl = ttl_seconds

    def lock_for(self, session_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(session_id, threading.Lock())

    def get(self, session_id: str) -> list[types.Content]:
        with self._guard:
            entry = self._data.get(session_id)
            if not entry or time.time() - entry[0] > self.ttl:
                return []
            self._data.move_to_end(session_id)
            return list(entry[1])

    def save(self, session_id: str, history: list[types.Content], limit: int) -> None:
        history = trim_history(history, limit)
        with self._guard:
            self._data[session_id] = (time.time(), history)
            self._data.move_to_end(session_id)
            while len(self._data) > self.max_sessions:
                old, _ = self._data.popitem(last=False)
                self._locks.pop(old, None)

    def reset(self, session_id: str) -> None:
        with self._guard:
            self._data.pop(session_id, None)


def _is_user_text(content) -> bool:
    """A message the customer said: a Gemini Content or an OpenAI-style {"role": "user", ...} dict."""
    if isinstance(content, dict):
        return content.get("role") == "user" and bool(content.get("content"))
    return content.role == "user" and any(p.text for p in (content.parts or []))


def trim_history(history: list[types.Content], limit: int) -> list[types.Content]:
    """Keep the last `limit` contents, cutting only at a user text message so a
    function call is never separated from its response."""
    if len(history) <= limit:
        return history
    start = len(history) - limit
    for idx in range(start, len(history)):
        if _is_user_text(history[idx]):
            return history[idx:]
    # No clean boundary inside the window: keep from the last user text.
    for idx in range(len(history) - 1, -1, -1):
        if _is_user_text(history[idx]):
            return history[idx:]
    return []


history_store = HistoryStore()


# ---------------------------------------------------------------- compaction for OpenAI-style message lists
SUMMARY_PREFIX = "EARLIER IN THIS CALL (summary of older turns): "
SUMMARY_KEEP = 4          # older caller lines kept in the rolling summary
SUMMARY_LINE_CHARS = 90   # each one shortened to this


def estimate_tokens(messages: list[dict]) -> int:
    """Rough token count (about 4 characters per token, plus a little per message and tool call)."""
    total = 0
    for m in messages:
        total += len(str(m.get("content") or "")) // 4 + 4
        for call in m.get("tool_calls") or []:
            total += len(str((call.get("function") or {}).get("arguments") or "")) // 4 + 8
    return total


def _turns(messages: list[dict]) -> tuple[list[str], list[list[dict]]]:
    """Split into (summary lines, turns). A turn starts at a caller message; the summary message is pulled out."""
    summary: list[str] = []
    turns: list[list[dict]] = []
    for m in messages:
        content = str(m.get("content") or "")
        if m.get("role") == "system" and content.startswith(SUMMARY_PREFIX):
            summary = [s for s in content[len(SUMMARY_PREFIX):].split(" · ") if s]
            continue
        if m.get("role") == "user" or not turns:
            turns.append([])
        turns[-1].append(m)
    return summary, turns


def _collapse(turn: list[dict]) -> list[dict]:
    """An older turn without its tool calls / results: what the caller said and what was answered. Facts from
    tools (cart, address, quote) are re-sent fresh in STATE every turn, so nothing is lost."""
    caller = [m for m in turn if m.get("role") == "user"][:1]
    said = [m for m in turn if m.get("role") == "assistant" and not m.get("tool_calls") and m.get("content")]
    return caller + said[-1:]


def compact_history(messages: list[dict], token_budget: int, full_turns: int = 2) -> list[dict]:
    """Keep the conversation small but useful:
    1. the newest `full_turns` turns stay complete (tool calls + results, so the model sees what just happened);
    2. older turns are collapsed to caller line + final answer;
    3. if it's still over `token_budget`, the oldest turns are dropped and their caller lines go into a short
       rolling summary, so small details ("it's for a birthday", "less spicy") aren't forgotten.
    Cuts only happen at caller messages, so a tool call is never separated from its result."""
    summary, turns = _turns(messages)
    if not turns:
        return messages
    keep_from = max(0, len(turns) - full_turns)
    turns = [_collapse(t) if i < keep_from else t for i, t in enumerate(turns)]
    while len(turns) > 1 and estimate_tokens([m for t in turns for m in t]) > token_budget:
        dropped = turns.pop(0)
        line = next((str(m.get("content") or "") for m in dropped if m.get("role") == "user"), "")
        if line:
            summary.append(" ".join(line.split())[:SUMMARY_LINE_CHARS])
    summary = summary[-SUMMARY_KEEP:]
    out = [m for t in turns for m in t]
    if summary:
        out.insert(0, {"role": "system", "content": SUMMARY_PREFIX + " · ".join(summary)})
    return out
