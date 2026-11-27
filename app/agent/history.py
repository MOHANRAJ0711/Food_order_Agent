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
