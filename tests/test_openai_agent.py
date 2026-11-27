"""The OpenAI-compatible agent (Groq / Ollama...) with a scripted fake model: no network."""
import json

import pytest

from app.agent.gemini_client import LLMUnavailableError
from app.agent.history import HistoryStore, trim_history
from app.agent.openai_agent import OPENAI_TOOLS, OpenAICompatAgent, _clean_reply
from app.database import SessionLocal
from app.services import cart_service, session_service


def _call(name, args, cid):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _msg(content=None, calls=None):
    m = {"role": "assistant", "content": content}
    if calls:
        m["tool_calls"] = calls
    return {"choices": [{"message": m}]}


class Script:
    """Plays back canned model responses and records what the agent sent."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    def __call__(self, messages, tools=None, temperature=0.4):
        self.requests.append(messages)
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def test_tool_schema_is_standard_json_schema():
    add = next(t for t in OPENAI_TOOLS if t["function"]["name"] == "add_to_cart")["function"]["parameters"]
    assert add["type"] == "object" and add["properties"]["quantity"]["type"] == "integer"
    sched = next(t for t in OPENAI_TOOLS if t["function"]["name"] == "set_order_type")["function"]["parameters"]
    assert sched["properties"]["order_type"]["enum"] == ["delivery", "takeaway"]


def test_parallel_tools_reply_and_history(sid):
    model = Script(
        _msg(calls=[_call("add_to_cart", {"food_name": "Chicken Biryani", "quantity": 2}, "a"),
                    _call("add_to_cart", {"food_name": "Coca-Cola", "quantity": 1}, "b")]),
        _msg("Done! Two Chicken Biryani and a Coke - 620 rupees so far."),
        _msg("Anything else?"),
    )
    agent = OpenAICompatAgent(completion=model, store=HistoryStore())
    reply = agent.chat(sid, "two chicken biryani and a coke")
    assert reply.cart["item_count"] == 3 and reply.cart["subtotal"] == 620
    assert [c["name"] for c in reply.tool_calls] == ["add_to_cart", "add_to_cart"]
    tool_msgs = [m for m in model.requests[1] if m["role"] == "tool"]
    assert {m["tool_call_id"] for m in tool_msgs} == {"a", "b"} and json.loads(tool_msgs[0]["content"])["ok"]
    agent.chat(sid, "thanks")
    roles = [m["role"] for m in model.requests[-1]]
    assert roles == ["system", "user", "assistant", "tool", "tool", "assistant", "user"]


def test_bad_json_arguments_are_reported_not_crashed(sid):
    bad = {"id": "x", "type": "function", "function": {"name": "add_to_cart", "arguments": "{not json"}}
    model = Script(_msg(calls=[bad]), _msg("Sorry, which dish was that?"))
    reply = OpenAICompatAgent(completion=model, store=HistoryStore()).chat(sid, "add biryani")
    assert reply.cart["is_empty"]
    assert json.loads(model.requests[1][-1]["content"])["error"] == "invalid_arguments"


def test_failure_before_tools_is_an_error_after_tools_a_real_answer(sid):
    with pytest.raises(LLMUnavailableError):
        OpenAICompatAgent(completion=Script(LLMUnavailableError("busy")), store=HistoryStore()).chat(sid, "hi")
    model = Script(_msg(calls=[_call("add_to_cart", {"food_name": "Sprite", "quantity": 2}, "s")]),
                   LLMUnavailableError("busy"))
    reply = OpenAICompatAgent(completion=model, store=HistoryStore()).chat(sid, "two sprites")
    assert "2 Sprite" in reply.reply and reply.cart["item_count"] == 2


def test_language_note_and_end_call(sid):
    model = Script(_msg(calls=[_call("end_call", {}, "e")]), _msg("நன்றி! மீண்டும் அழையுங்கள்."))
    reply = OpenAICompatAgent(completion=model, store=HistoryStore()).chat(sid, "sari bye", language="ta-IN")
    assert reply.end_call and "ONLY in Tamil script" in model.requests[0][0]["content"]


def test_ignored_background_talk(sid):
    reply = OpenAICompatAgent(completion=Script(_msg("IGNORE")), store=HistoryStore()).chat(sid, "switch off the tv")
    assert reply.ignored and reply.reply == ""


def test_reasoning_tags_are_stripped():
    assert _clean_reply("<think>they want 2</think>Two biryani, done!") == "Two biryani, done!"


def test_trim_history_handles_openai_messages():
    u = lambda t: {"role": "user", "content": t}  # noqa: E731
    call = {"role": "assistant", "content": None, "tool_calls": [{"id": "1"}]}
    tool = {"role": "tool", "tool_call_id": "1", "content": "{}"}
    hist = [u("1"), call, tool, {"role": "assistant", "content": "ok"}, u("2"), call, tool]
    assert trim_history(hist, 4)[0] == u("2")


def test_whisper_path_and_phantoms(monkeypatch):
    import dataclasses
    import math
    import struct
    import io
    import wave

    from app.agent import openai_compat
    from app.voice import stt

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(struct.pack("<8000h", *[int(5000 * math.sin(i / 7)) for i in range(8000)]))
    audio = buf.getvalue()
    settings = dataclasses.replace(stt.get_settings(), stt_provider="whisper")
    monkeypatch.setattr(stt, "get_settings", lambda: settings)
    seen = {}

    def fake(audio_bytes, mime, prompt="", language=None):
        seen.update(language=language, prompt=prompt)
        return seen.get("answer", "Two chicken biryani please")

    monkeypatch.setattr(openai_compat, "transcribe", fake)
    assert stt.transcribe(audio, "audio/wav", language="ta-IN") == "Two chicken biryani please"
    assert seen["language"] == "ta" and "Chicken Biryani" in seen["prompt"]
    seen["answer"] = "Thank you."
    assert stt.transcribe(audio, "audio/wav") == ""  # Whisper's noise phantom
    assert seen["language"] is None  # English: auto-detect (Tanglish keeps working)


def test_agent_factory_picks_provider(monkeypatch):
    import dataclasses

    from app.agent import gemini_agent

    for provider, cls in (("groq", "OpenAICompatAgent"), ("gemini", "FoodOrderAgent")):
        settings = dataclasses.replace(gemini_agent.get_settings(), llm_provider=provider)
        monkeypatch.setattr(gemini_agent, "get_settings", lambda s=settings: s)
        monkeypatch.setattr(gemini_agent, "_agent", None)
        assert type(gemini_agent.get_agent()).__name__ == cls


def test_lite_mode_is_small_and_complete(sid):
    """Groq's free tier allows 8k tokens a minute per model: lite requests must stay around 2k tokens."""
    import json as _json

    from app.agent.openai_agent import LITE_TOOLS
    from app.agent.prompts import build_system_prompt
    from app.agent.tools import TOOL_NAMES
    from app.services import session_service as ss

    with SessionLocal() as db:
        s = ss.get_or_create_session(db, sid)
        db.commit()
        prompt = build_system_prompt(db, s, lite=True)
    tools = _json.dumps(LITE_TOOLS)
    assert (len(prompt) + len(tools)) / 4 < 2600, (len(prompt), len(tools))
    assert "Chicken Biryani 280" in prompt and "Fish Fry" not in prompt  # live menu, available dishes only
    assert {t["function"]["name"] for t in LITE_TOOLS} <= TOOL_NAMES  # every lite tool really exists


def test_lite_agent_uses_lite_tools_and_compacts_history(sid, monkeypatch):
    import dataclasses

    from app.agent import openai_agent

    settings = dataclasses.replace(openai_agent.get_settings(), prompt_profile="lite")
    monkeypatch.setattr(openai_agent, "get_settings", lambda: settings)
    seen_tools = []

    def model(messages, tools=None, temperature=0.4):
        seen_tools.append(tools)
        if len(seen_tools) == 1:
            return _msg(calls=[_call("search_menu", {"query": "chicken"}, "q")])
        return _msg("We have Chicken 65, Chicken Biryani and Butter Chicken.")

    store = HistoryStore()
    agent = openai_agent.OpenAICompatAgent(completion=model, store=store)
    agent.chat(sid, "what chicken dishes do you have")
    assert seen_tools[0] is openai_agent.LITE_TOOLS
    tool_msg = next(m for m in store.get(sid) if m["role"] == "tool")
    assert len(tool_msg["content"]) <= 410


def test_rate_limited_model_falls_over_to_the_next(monkeypatch):
    import dataclasses

    from app.agent import openai_compat

    settings = dataclasses.replace(openai_compat.get_settings(), llm_model="big", llm_fallback_models=["small"])
    monkeypatch.setattr(openai_compat, "get_settings", lambda: settings)
    tried = []

    def fake_post(path, model, retries, **kw):
        tried.append(model)
        if model == "big":
            raise openai_compat._ProviderError(429, "rate limit", "3")
        return {"choices": [{"message": {"content": "ok"}}]}

    monkeypatch.setattr(openai_compat, "_post", fake_post)
    assert openai_compat.chat_completion([{"role": "user", "content": "hi"}])["choices"][0]["message"]["content"] == "ok"
    assert tried == ["big", "small"]


# ------------------------------------------------------------------ fact-check of replies (seen live on the free model)
def test_grounding_drops_invented_order_and_time():
    from app.agent.grounding import ground_reply

    reply = ("The cart now has exactly: two Chicken Biryani (less spicy). Subtotal 560 rupees. Could you give me your "
             "name?Sure, what's your name?Thank you. Your order has been placed. The order ID is 123456. Enjoy!")
    safe, dropped = ground_reply(reply, ["... subtotal 560 ..."], None, {"update_cart"})
    assert safe.endswith("Could you give me your name?") and "123456" not in safe
    safe, dropped = ground_reply("Delivery to door 21. Estimated delivery time about 45 minutes. Does that look right?",
                                 ["door 21 Gandhi Road"], None, set())
    assert "45 minutes" not in safe and safe.startswith("Delivery to door 21.")


def test_grounding_keeps_backed_facts():
    from app.agent.grounding import ground_reply

    sources = ['{"delivery_time": "1:08 PM today", "minutes_from_now": 92, "total_amount": 260.5}',
               "- Shop status, Chennai kitchen: open until 11:00 PM (hours 10:00 AM to 11:00 PM)"]
    reply = "Your total is 260.5 rupees and it'll reach you around 1:08 PM, in about 92 minutes. We close at 11 pm."
    assert ground_reply(reply, sources, None, {"place_order"})[0] == reply
    real = "Your order ORD-261127-AB12C is placed."
    assert ground_reply(real, ["ORD-261127-AB12C"], "ORD-261127-AB12C", {"place_order"})[0] == real
    assert ground_reply("Your order ORD-261127-ZZZZZ is placed.", ["ORD-261127-AB12C"], "ORD-261127-AB12C",
                        {"place_order"})[0] == ""


def test_agent_reply_is_fact_checked(sid):
    model = Script(_msg(calls=[_call("add_to_cart", {"food_name": "Sprite", "quantity": 2}, "s")]),
                   _msg("Done, two Sprite. It will reach you in 30 minutes. Your order has been placed!"))
    reply = OpenAICompatAgent(completion=model, store=HistoryStore()).chat(sid, "two sprites")
    assert "30 minutes" not in reply.reply and "placed" not in reply.reply and reply.reply.startswith("Done")


def test_dropped_wrong_total_is_replaced_by_the_real_one(sid):
    model = Script(_msg(calls=[_call("add_to_cart", {"food_name": "Chicken Biryani", "quantity": 2}, "c")]),
                   _msg("Done, two Chicken Biryani. That comes to 597.20 rupees. Anything else?"))
    reply = OpenAICompatAgent(completion=model, store=HistoryStore()).chat(sid, "two chicken biryani")
    assert "597" not in reply.reply and "The total comes to 588 rupees." in reply.reply  # 560 + 5% tax, free delivery


def test_prompt_money_is_not_scientific_notation(sid):
    from app.agent.prompts import build_system_prompt

    with SessionLocal() as db:
        s = session_service.get_or_create_session(db, sid)
        db.commit()
        for lite in (True, False):
            text = build_system_prompt(db, s, lite=lite)
            assert "E+" not in text and "40 rupees" in text


@pytest.mark.parametrize("text,hint", [
    ("rendu chicken biryani venum", "rendu = 2"), ("moonu coke", "moonu = 3"), ("do biryani chahiye", "do = 2"),
    ("what do you have", None), ("I do not want onion", None), ("two chicken biryani", None),
])
def test_tamil_hindi_number_words(text, hint):
    from app.agent.gemini_agent import number_hints

    assert (hint in number_hints(text)) if hint else number_hints(text) == ""


def test_fact_check_understands_tamil_money_and_times():
    from app.agent.grounding import ground_reply

    src = ['"total_amount": 334', "1:08 PM today"]
    safe, dropped = ground_reply("மொத்தம் 336.20 ரூ. 1:25 மணிக்கு வரும். சரியா?", src, None, set())
    assert safe == "சரியா?" and len(dropped) == 2
    ok = "மொத்தம் 334 ரூ. 1:08 மணிக்கு வரும். சரியா?"
    assert ground_reply(ok, src, None, set())[0] == ok


def test_replacement_fact_follows_the_callers_language(sid):
    model = Script(_msg(calls=[_call("add_to_cart", {"food_name": "Chicken Biryani", "quantity": 2}, "c")]),
                   _msg("இரண்டு Chicken Biryani சேர்த்தேன். மொத்தம் 655 ரூ."))
    reply = OpenAICompatAgent(completion=model, store=HistoryStore()).chat(sid, "rendu chicken biryani", language="ta-IN")
    assert "655" not in reply.reply and "மொத்தம் 588 ரூபாய்." in reply.reply


@pytest.mark.parametrize("said,dish,expected", [
    ("do chicken biryani chahiye", "Chicken Biryani", 2), ("rendu chicken biryani venum", "Chicken Biryani", 2),
    ("2 chicken biryani and 3 coca cola", "Coca-Cola", 3), ("two plates of chicken biryani", "Chicken Biryani", 2),
    ("a mango lassi please", "Mango Lassi", 1), ("chicken biryani please", "Chicken Biryani", None),
    ("what do you have, chicken biryani?", "Chicken Biryani", None),
])
def test_quantity_from_speech(said, dish, expected):
    from app.agent.tools import quantity_from_speech

    assert quantity_from_speech(dish, said) == expected


def test_callers_number_beats_the_models(sid):
    from app.agent.tools import ToolExecutor

    with SessionLocal() as db:
        s = session_service.get_or_create_session(db, sid)
        db.commit()
        ex = ToolExecutor(db, s, caller_said=["do chicken biryani chahiye"])
        assert ex.execute("add_to_cart", {"food_name": "Chicken Biryani", "quantity": 1})["quantity_in_cart"] == 2


def test_simple_cart_turn_needs_one_request(sid, monkeypatch):
    import dataclasses

    from app.agent import openai_agent

    settings = dataclasses.replace(openai_agent.get_settings(), prompt_profile="lite")
    monkeypatch.setattr(openai_agent, "get_settings", lambda: settings)
    model = Script(_msg(calls=[_call("add_to_cart", {"food_name": "Chicken Biryani", "quantity": 2}, "c")]))
    reply = openai_agent.OpenAICompatAgent(completion=model, store=HistoryStore()).chat(
        sid, "rendu chicken biryani venum", language="ta-IN")
    assert len(model.requests) == 1  # no second request to phrase the answer
    assert "2 Chicken Biryani" in reply.reply and "டெலிவரியா டேக்அவேயா" in reply.reply


def test_lite_request_stays_small(sid):
    import json as _json

    from app.agent.gemini_agent import language_note
    from app.agent.openai_agent import LITE_TOOLS
    from app.agent.prompts import build_system_prompt

    with SessionLocal() as db:
        s = session_service.get_or_create_session(db, sid)
        db.commit()
        size = len(build_system_prompt(db, s, lite=True)) + len(_json.dumps(LITE_TOOLS))
    size += len(language_note("rendu chicken biryani venum", "ta-IN"))
    assert size / 4 < 1800, size / 4  # was ~2700 before trimming


def test_slim_tool_results():
    from app.agent.openai_agent import _slim

    r = _slim({"ok": True, "cart": {"items": [1]}, "cart_now": "two", "note": None, "subtotal": 560.0, "x": []})
    assert r == {"ok": True, "cart_now": "two", "subtotal": 560}


# ------------------------------------------------------------------ history compaction
def _turn(i, with_tools=True):
    msgs = [{"role": "user", "content": f"caller line {i} " + "x" * 40}]
    if with_tools:
        msgs += [{"role": "assistant", "content": None,
                  "tool_calls": [{"id": f"t{i}", "type": "function",
                                  "function": {"name": "add_to_cart", "arguments": '{"food_name": "Sprite"}'}}]},
                 {"role": "tool", "tool_call_id": f"t{i}", "content": '{"ok": true, "cart_now": "' + "y" * 200 + '"}'}]
    msgs.append({"role": "assistant", "content": f"answer {i}"})
    return msgs


def test_compaction_collapses_old_turns_and_keeps_recent_ones_whole():
    from app.agent.history import compact_history

    history = [m for i in range(4) for m in _turn(i)]
    out = compact_history(history, token_budget=10_000, full_turns=2)
    tools = [m for m in out if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tools] == ["t2", "t3"]  # only the last two turns keep tool details
    assert {"role": "assistant", "content": "answer 0"} in out and out[0]["content"].startswith("caller line 0")


def test_compaction_respects_budget_and_summarises_what_it_drops():
    from app.agent.history import SUMMARY_PREFIX, compact_history, estimate_tokens

    history = [m for i in range(12) for m in _turn(i)]
    out = compact_history(history, token_budget=250, full_turns=2)
    assert estimate_tokens(out[1:]) <= 250 or len([m for m in out if m["role"] == "user"]) == 1
    assert out[0]["role"] == "system" and out[0]["content"].startswith(SUMMARY_PREFIX)
    assert "caller line" in out[0]["content"] and out[0]["content"].count(" · ") <= 3  # rolling, at most 4 lines
    # every tool result still has its tool call (providers reject orphans)
    call_ids = {c["id"] for m in out for c in m.get("tool_calls") or []}
    assert all(m["tool_call_id"] in call_ids for m in out if m["role"] == "tool")
    assert out[1]["role"] == "user"  # the kept part starts at a caller message


def test_summary_rolls_forward_across_turns():
    from app.agent.history import compact_history

    history = []
    for i in range(10):
        history = compact_history(history + _turn(i, with_tools=False), token_budget=60, full_turns=1)
    summary = history[0]["content"]
    assert "caller line 7" in summary and "caller line 2" not in summary  # newest dropped lines kept, oldest roll off
    assert history[-1]["content"] == "answer 9"


def test_agent_sends_compacted_history(sid, monkeypatch):
    import dataclasses

    from app.agent import openai_agent

    settings = dataclasses.replace(openai_agent.get_settings(), prompt_profile="lite", history_token_budget=120)
    monkeypatch.setattr(openai_agent, "get_settings", lambda: settings)
    store = HistoryStore()
    model = Script(*[_msg(f"reply {i} " + "z" * 120) for i in range(8)])
    agent = openai_agent.OpenAICompatAgent(completion=model, store=store)
    for i in range(8):
        agent.chat(sid, f"message number {i}")
    sent = model.requests[-1]
    assert any(m["role"] == "system" and "EARLIER IN THIS CALL" in m["content"] for m in sent[1:])
    assert len(sent) < 10  # not the whole call
