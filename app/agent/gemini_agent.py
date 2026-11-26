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
from app.services import cart_service, session_service

log = logging.getLogger(__name__)

FALLBACK_REPLY = "Sorry, I didn't quite get that. Could you say it again?"
IGNORE_REPLY = re.compile(r"\W*ignore\W*", re.IGNORECASE)
MAX_MESSAGE_CHARS = 2000


@dataclass
class AgentReply:
    reply: str
    session_id: str
    tool_calls: list[dict] = field(default_factory=list)
    cart: dict | None = None
    order_id: str | None = None
    awaiting_confirmation: str | None = None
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

    def chat(self, session_id: str, message: str) -> AgentReply:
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
                executor = ToolExecutor(db, session)
                reply_text = ""

                for _ in range(self.settings.agent_max_tool_rounds):
                    # Rebuild the prompt each round so the state snapshot stays fresh.
                    config = self._config(build_system_prompt(db, session))
                    response = generate_with_retry(
                        self.client, model=self.settings.gemini_model, contents=history + turn, config=config
                    )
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
                )

    def reset(self, session_id: str) -> None:
        self.store.reset(session_id)


_agent: FoodOrderAgent | None = None


def get_agent() -> FoodOrderAgent:
    global _agent
    if _agent is None:
        _agent = FoodOrderAgent()
    return _agent


__all__ = ["FoodOrderAgent", "AgentReply", "get_agent", "LLMUnavailableError"]
