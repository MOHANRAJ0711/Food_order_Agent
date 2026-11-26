# Food Order AI Voice Agent (Gemini + Function Calling)

A voice-enabled food-ordering assistant. Customers talk (or type) to the agent. **Google Gemini** works out what they want and calls backend **tools** to search the menu, manage the cart, calculate the bill, collect delivery details, and place, track or cancel orders. All data lives in **PostgreSQL** through SQLAlchemy, and the backend is **FastAPI**.

```
Customer voice/text ─▶ STT (Gemini audio or browser) ─▶ Gemini LLM ─▶ function call
        ▲                                                            │
        │                                                  ToolExecutor (validates)
   TTS (Gemini or browser)                                           │
        │                                                  Service layer (business rules)
   Gemini response ◀── tool result (JSON) ◀──────────────── PostgreSQL (SQLAlchemy)
```

## Features

| Area | What's implemented |
|---|---|
| Voice | Mic recording, re-encoded in the browser to 16 kHz WAV, then Gemini transcription. Optional browser Web Speech API. Replies spoken with Gemini TTS, falling back to the browser voice. |
| Menu | 33 seeded dishes in 7 categories. Natural-language search with synonyms, typo tolerance, and veg/non-veg and max-price filters. Availability checks and item details. |
| Cart | Add (repeat adds increase the quantity), update (0 removes), remove, view, and clear (with confirmation). Quantity limits apply, and names like "the biryani" resolve against the cart. Ambiguous names return candidates. |
| Bill | Subtotal, coupon discount, 5% tax, delivery charge (free above ₹499), total. All values are computed server-side from DB prices. |
| Delivery | Name, phone, address, landmark and instructions, collected step by step and validated. Saved in the session so the agent never re-asks, and linked to a customer profile. |
| Orders | Two-step placement with a confirmation token, backend-generated order IDs, duplicate-submission protection, tracking (with optional time-based status progression), history, and cancellation (only while Pending or Confirmed). |
| Safety | The LLM never touches the DB, and prices, IDs and statuses never come from it. Unknown tool arguments are dropped. Irreversible actions need confirmation from the customer in a **later turn**. API keys are read from the environment, and Gemini calls retry with backoff. |

## Project structure

```
app/
  config.py            settings & business rules (env driven)
  database.py          engine / sessions
  models.py            ORM: customers, categories, menu_items, cart, cart_items,
                       orders, order_items, sessions
  seed.py              sample menu
  services/            ← all business logic & validation (no LLM code)
    menu_service.py  cart_service.py  billing_service.py
    customer_service.py  order_service.py  session_service.py
  agent/               ← LLM layer
    tools.py           Gemini function declarations + ToolExecutor
    prompts.py         system prompt + live session snapshot
    gemini_agent.py    function-calling loop
    gemini_client.py   client + retry/backoff
    history.py         per-session conversation memory
  voice/stt.py, tts.py Gemini speech-to-text / text-to-speech
  api/                 FastAPI routers (menu, sessions, chat/voice, admin)
  main.py              app entry point (also serves the frontend)
frontend/              index.html, styles.css, app.js (vanilla JS)
tests/                 pytest suite (services, REST flow, agent with fake Gemini)
postman/               Postman collection
```

## Quick start

### 1. Get a Gemini API key
Create one at <https://aistudio.google.com/apikey>.

### 2a. Run everything with Docker (recommended)
```bash
cp .env.example .env          # then put your key in GEMINI_API_KEY
docker compose up --build
```
Open <http://localhost:8000>. The menu is seeded automatically on first start.

### 2b. Run locally (Python 3.11+)
```bash
python -m venv .venv
.venv\Scripts\activate         # Windows   (Linux/macOS: source .venv/bin/activate)
pip install -r requirements-dev.txt
cp .env.example .env          # add GEMINI_API_KEY

docker compose up -d db       # PostgreSQL on localhost:5433
uvicorn app.main:app --reload
```
Open <http://localhost:8000>. API docs are at <http://localhost:8000/docs>.

> **No PostgreSQL?** Set `DATABASE_URL=sqlite:///./food_agent.db` in `.env` and skip the `db` container.
> **Using your own PostgreSQL?** Point `DATABASE_URL` at it, e.g. `postgresql+psycopg://user:pass@localhost:5432/foodagent`. The tables are created on startup.

> The Docker database is published on **port 5433** so it doesn't clash with a locally installed PostgreSQL on 5432.

### Microphone note
Browsers only allow microphone access on `https://` or `http://localhost`. Click the mic, speak, and click again to send. **Ctrl+M** toggles the mic.

## Configuration (`.env`)

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | – | Required for chat/voice. REST APIs work without it. |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Model for reasoning and function calling |
| `GEMINI_TTS_MODEL` | `gemini-2.5-flash-preview-tts` | Text-to-speech model |
| `GEMINI_TTS_VOICE` | `Kore` | Prebuilt TTS voice |
| `DATABASE_URL` | Postgres on `localhost:5433` | SQLAlchemy URL |
| `TAX_RATE`, `DELIVERY_CHARGE`, `FREE_DELIVERY_THRESHOLD` | `0.05`, `40`, `499` | Billing rules |
| `MAX_QUANTITY_PER_ITEM` | `20` | Cart limit |
| `SIMULATE_ORDER_PROGRESS` | `true` | Moves the status forward over time (Confirmed → Preparing → Out for Delivery → Delivered) for demos |
| `ADMIN_API_KEY` | – | Enables `/api/admin/*` (sent as the `X-Admin-Key` header) |

Model names change over time. If Google retires a model, set the newer name in `.env`; no code change is needed.

Coupons are defined in `app/services/billing_service.py`: `WELCOME10` (10% off up to ₹100 on ₹300+), `FLAT50` (₹50 off on ₹600+), `FREEDEL` (free delivery on ₹200+).

## Gemini tools

`search_menu`, `get_menu`, `check_availability`, `get_food_details`, `add_to_cart`, `update_cart`, `remove_from_cart`, `view_cart`, `clear_cart`, `calculate_bill`, `get_delivery_details`, `set_delivery_details`, `place_order`, `track_order`, `get_order_history`, `cancel_order`

The tools never receive the customer or session identity from the model. `ToolExecutor` injects it from the server-side session.

### How confirmation is enforced
1. `place_order(confirm=false)` validates the cart, availability and delivery details, calculates the final bill, and stages a pending action. That action stores a fingerprint of the cart, delivery details and coupon, plus the current turn number.
2. The agent reads the bill to the customer and asks them to confirm.
3. `place_order(confirm=true)` only executes if **all** of these hold:
   - the pending action was staged in an *earlier* user turn, so the model can't confirm on the customer's behalf in the same turn;
   - the fingerprint is unchanged;
   - every item is still available;
   - the total still matches.

   If anything changed, the order is re-staged and the agent asks again.
4. The order ID is generated by the backend, and the cart is emptied. Re-submitting the same confirmation token returns the existing order instead of creating a duplicate.

`cancel_order` and `clear_cart` use the same mechanism.

## REST API (summary)

| Method | Path | Description |
|---|---|---|
| GET | `/api/menu`, `/api/menu/search?q=`, `/api/menu/{id}`, `/api/menu/{id}/availability` | Menu |
| POST | `/api/sessions` | New session ID |
| GET/POST/PATCH/DELETE | `/api/sessions/{sid}/cart[/items[/{food_id}]]` | Cart |
| GET | `/api/sessions/{sid}/bill?coupon_code=` | Bill |
| GET/PUT | `/api/sessions/{sid}/delivery` | Delivery details |
| POST | `/api/sessions/{sid}/orders/prepare` → `/api/sessions/{sid}/orders` | Two-step order placement |
| GET | `/api/sessions/{sid}/orders`, `/orders/latest`, `/orders/{order_id}?phone=` | History and tracking |
| POST | `/api/sessions/{sid}/orders/{order_id}/cancel` `{confirm}` | Cancel |
| POST | `/api/chat` `{session_id, message}` | Text conversation with the agent |
| POST | `/api/voice/chat` (multipart: `session_id`, `audio`) | Voice in → transcript and reply |
| POST | `/api/voice/transcribe`, `/api/voice/tts` | STT / TTS |
| PATCH | `/api/admin/orders/{id}/status`, `/api/admin/menu/{id}/availability` | Restaurant operations |

Import `postman/FoodOrderAgent.postman_collection.json` into Postman. The prepare and place requests save the token and order ID into collection variables automatically.

## Tests

```bash
pytest -q                                   # SQLite, no network needed
TEST_DATABASE_URL=postgresql+psycopg://foodagent:foodagent@localhost:5433/foodagent_test pytest -q
```
The suite covers menu search, cart rules, bill maths, delivery validation, the full REST order flow, duplicate and stale confirmations, admin authorisation, the agent's confirmation guards, and the function-calling loop. The loop is tested against a scripted fake Gemini client that makes parallel tool calls.

For the PostgreSQL run, create the test database first: `docker compose exec db psql -U foodagent -c "CREATE DATABASE foodagent_test;"`

## Development phases → where to look

1. Setup and DB design: `models.py`, `database.py`, `seed.py`
2. Menu APIs and search: `services/menu_service.py`, `api/menu.py`
3. Cart and billing: `services/cart_service.py`, `services/billing_service.py`
4. Gemini function calling: `agent/`
5. Orders and tracking: `services/order_service.py`
6. STT/TTS: `voice/`, `/api/voice/*`
7. Frontend: `frontend/`
8. Docker: `Dockerfile`, `docker-compose.yml`

## Known limitations / next steps
- **Customer identity is phone-based with no OTP.** Anyone who enters a phone number in a session can see that number's order history. Add OTP verification before using this in production.
- Conversation history is kept in memory per process. Cart, delivery details and orders are in the DB, so a restart loses only conversational nuance. For multiple app instances, move the history to Redis.
- Tables are created with `create_all`. Use Alembic for schema migrations in production.
- There is no payment integration (cash or UPI on delivery is assumed).
- LangGraph was optional in the spec and isn't used. The function-calling loop in `agent/gemini_agent.py` is small and explicit.
#   F o o d _ o r d e r _ A g e n t  
 