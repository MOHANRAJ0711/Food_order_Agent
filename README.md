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
| `MAX_QUANTITY_PER_ITEM` | `3000` | Sanity cap per dish; real limits come from kitchen capacity |
| `SIMULATE_ORDER_PROGRESS` | `true` | Moves the status forward along the kitchen schedule (Scheduled → Confirmed → Preparing → Out for Delivery → Delivered) for demos |
| `SHOP_TIMEZONE` | `Asia/Kolkata` | Opening hours and dates are in this timezone; the database stores UTC |
| `BRANCH_OPEN` / `BRANCH_CLOSE` | `10:00` / `23:00` | Default hours for seeded branches (each branch can be changed via the admin API) |
| `DELIVERY_RADIUS_KM` | `50` | Delivery radius around each branch |
| `AVG_DELIVERY_SPEED_KMPH`, `ROAD_FACTOR`, `MIN_TRAVEL_MINUTES`, `PACKING_MINUTES` | `25`, `1.3`, `10`, `5` | Travel time = straight-line km × road factor ÷ speed (at least the minimum), plus packing |
| `SCHEDULE_RECHECK_TOLERANCE_MIN` | `10` | Re-confirm if the delivery time slipped more than this between quote and confirmation |
| `BULK_CANCEL_CUTOFF_HOURS` | `24` | Big advance orders can't be cancelled within this many hours of delivery |
| `MAX_ADVANCE_DAYS` | `60` | Furthest date that can be booked |
| `ALLOW_PREBOOK_WHEN_CLOSED` | `false` | Take advance bookings while the kitchen is closed |

## Salem hotel (default `SEED_PROFILE=salem`)

The app runs as **one hotel in Salem** (kitchen at Five Roads). On start-up an existing database is converted in place: other kitchens are deactivated (their past orders are kept), and the Salem address data from `app/data/salem.py` is loaded:

- **Salem city localities** with the owner's PIN codes (636001–636017), and **district towns** with PINs and taluks.
- **All 385 Salem District villages** by block. The first block in the supplied list had no heading; it's Thalaivasal block, judging by its villages.
- **Landmarks** (Periyar University, Sona College, New/Old Bus Stand, Salem Junction, Steel Plant…), each mapped to the area it stands in. Mappings marked `verified: false` should be checked by the owner.

Behaviour:
- **Every call is a new caller with an empty cart.** Past orders can be checked on any call with the **order number + the mobile number used for it**. Spoken IDs like "O R D 2 6 1 1 2 7 …" are understood. A failed lookup always gets the same neutral answer, and after 5 failures the agent offers staff help.
- **Existing orders:** when a caller gives their mobile number, their active orders are mentioned before a new order is taken. An unfinished cart from a call that dropped (in the last 2 hours) is offered back (`restore_draft`).
- **Address:** house/door number, street, area or locality (a landmark alone isn't enough), landmark and PIN. A village leads to "which town is it nearest to?"; the town decides delivery and travel time.
- **PIN codes are never guessed.** A PIN is *verified* only when the owner's table maps it to the area given. Otherwise the agent reads it back and asks the caller to confirm. A mismatch is pointed out.
- **Outside the delivery radius** (for example Attur at about 50.2 km with the default 50 km), the agent apologises and offers takeaway.
- **Statuses:** Ready (cooked, waiting for the rider), Rejected and Payment Failed (set by staff). Rejected orders free their kitchen capacity.
- **Staff corrections:** `GET /api/admin/localities?kind=town`, then `PATCH /api/admin/localities/{id}` with `lat`, `lng`, `pincode`, `parent` or `verified`. Town coordinates are approximate until corrected.
- `SEED_PROFILE=demo_multi_city` restores the earlier 3-kitchen sample data (used by the test suite).

## AI providers (Gemini, or open-source models via Groq / Ollama)

The agent runs on **Gemini** or on any **OpenAI-compatible** API. Set `GROQ_API_KEY` and it switches to Groq's hosted open-source models (`openai/gpt-oss-120b`, falling back to `openai/gpt-oss-20b`) with **Whisper large-v3** for speech-to-text. The assistant's voice comes from Microsoft's free neural voices (`TTS_PROVIDER=edge`): Tamil "Pallavi", English-India "Neerja" and Hindi "Swara", all female, picked by the script of each reply and cached for repeated phrases. These voices are used unofficially through the Edge Read-Aloud service via `edge-tts`, so they can change or stop working, and the page then falls back to the browser's voice. Use a paid voice (Gemini or Google Cloud) for real customers.

- **Lite mode** (`PROMPT_PROFILE=lite`, the default for Groq/Ollama) sends compact rules, a live menu with prices and 15 essential tools: about 1.7k tokens per request instead of 5.5k, so a conversation fits the free tier's per-minute token limit. All backend checks are unchanged.
- **History trimming** keeps each request small however long the call gets: the newest 2 turns are sent whole (tool calls and results), older turns are collapsed to what the caller said and what Priya answered, and once over the budget (`HISTORY_TOKEN_BUDGET`, default 700 tokens in lite mode, 3000 in full) the oldest turns are dropped into a short rolling summary ("EARLIER IN THIS CALL: ..."), keeping the last 4 caller lines. Cart, address and quote are re-sent fresh every turn, so trimming never loses order facts. Tune with `HISTORY_TOKEN_BUDGET` and `HISTORY_FULL_TURNS`.
- **Fact-check:** every reply on these providers is checked by `app/agent/grounding.py`. A duration, clock time or amount of money (English, Tamil or Hindi) that doesn't match a value the backend produced is removed and replaced by the real one. So are invented orders or order IDs, and run-on replies that play out several imaginary turns.
- **Number words:** Tamil/Hindi quantities in English letters ("rendu", "moonu", "do biryani") are passed to the model explicitly, so "rendu chicken biryani" is 2, not 1.
- **Rate limits:** per-minute limits are per model, so a 429 goes straight to the fallback model. Only when all models are limited does the app wait (up to 10 s). Expect a slow reply now and then on the free tier.

## Branches, delivery area and kitchen scheduling

Three kitchens are seeded (`app/seed.py`): **Chennai – T. Nagar**, **Coimbatore – Gandhipuram** and **Salem – Five Roads**, plus about 15 sample areas per city with pincodes. Some areas are deliberately outside the radius for testing: Kanchipuram, Arakkonam, Ooty, Palani, Attur (50.2 km) and Dharmapuri.

- **Area → branch.** The customer's area (a name, an alias or a 6-digit pincode, typed or found inside the address) is matched to a known locality. The nearest branch serves it if it's within the radius; otherwise the agent apologises and gives the distance.
- **Cooking time.** Each dish has minutes per batch, portions per batch and parallel stations: `cook = ceil(ceil(qty / batch_size) / stations) × minutes_per_batch`. For example, 50 Chicken Biryani is 2 batches cooked together, so 25 minutes.
- **Queue.** At most `stations × batch_size` portions of a dish can be on the stove at once. A new order starts at the first moment there's room, so a second big order waits for the first, while a small one can share the pot.
- **ETA** = queue wait + cooking + packing + travel. The agent explains it from the tool's `explanation`.
- **Daily capacity.** Each dish has a normal daily capacity. More than that needs notice: `notice_days = ceil(qty / advance_portions_per_day)`, so 1000 Chicken Biryani at 100 per day needs **10 days**. The customer is offered the earliest date and the most that can be made today, and can book a **scheduled** order. No single date can exceed `max_bulk_per_day`. Bulk orders are cooked by extra staff, so they don't use the normal daily capacity or block the normal stove queue.
- **Opening hours.** Orders are taken only while the branch is open, and **only if the food reaches the customer before closing time**. Otherwise the agent declines kindly, gives the reason and when to order next, keeps the cart, and offers any dishes that could still make it in time. Holidays are set per branch in `closed_dates`.
- **Concurrency.** Confirming an order locks the branch row (`SELECT … FOR UPDATE` on PostgreSQL), re-plans against live bookings and the clock, and asks the customer to re-confirm if the time slipped by more than 10 minutes. Cancelling frees the kitchen capacity.
- **Takeaway.** `set_order_type` switches between home delivery and collecting from a branch. Takeaway has no delivery charge or radius check, needs only a name and phone, gives a "ready for pickup" time, and the order waits as *Ready for Pickup* until staff mark it collected.
- **Customisation.** Each dish in the cart can carry a note ("less spicy, no onion"). It's read back, kept on the order for the kitchen, and changing it after the quote requires re-confirmation.
- **Changing a placed order.** Until cooking starts (`ORDER_ACCEPT_MINUTES` after an ASAP order, or the planned start of a scheduled one), `edit_order` reopens the order in the cart (two-step). The old order is cancelled, which frees its kitchen slot, and the changed order is placed with a new ID.
- **Safety nets.** Quantities above `LARGE_QUANTITY_CONFIRM` must be read back and confirmed in the next message (speech recognition turns "two" into "200"). An address without a door/flat number is flagged. Upset customers can be handed to a person (`request_human_support`, listed at `/api/admin/support-requests`). A database outage returns `503 database_unavailable` and never looks like success. The agent checks order status before re-placing after a timeout.
- **Schema upgrades.** `init_db()` adds any new model columns to existing tables (`ALTER TABLE … ADD COLUMN`), so an existing deployment upgrades in place on the next start.
| `ADMIN_API_KEY` | – | Enables `/api/admin/*` (sent as the `X-Admin-Key` header) |

Model names change over time. If Google retires a model, set the newer name in `.env`; no code change is needed.

Coupons are defined in `app/services/billing_service.py`: `WELCOME10` (10% off up to ₹100 on ₹300+), `FLAT50` (₹50 off on ₹600+), `FREEDEL` (free delivery on ₹200+).

## Gemini tools

`search_menu`, `get_menu`, `check_availability`, `get_food_details`, `add_to_cart`, `update_cart`, `remove_from_cart`, `view_cart`, `clear_cart`, `calculate_bill`, `get_delivery_details`, `set_delivery_details`, `check_delivery_area`, `get_shop_status`, `estimate_time`, `schedule_delivery`, `clear_schedule`, `set_order_type`, `set_item_note`, `get_recommendations`, `edit_order`, `request_human_support`, `place_order`, `track_order`, `get_order_history`, `cancel_order`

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
| GET | `/api/branches`, `/api/areas?city=`, `/api/areas/check?q=` | Kitchens (open now?), delivery areas, area check |
| PUT | `/api/sessions/{sid}/area` `{area}` | Set the delivery area |
| PUT | `/api/sessions/{sid}/order-type` `{order_type, branch}` | Delivery or takeaway |
| PUT | `/api/sessions/{sid}/cart/items/{food_id}/note` `{note}` | Customise a dish |
| POST | `/api/sessions/{sid}/orders/{order_id}/edit` `{confirm}` | Reopen a placed order for changes |
| POST | `/api/sessions/{sid}/support` `{reason}` | Ask for a human call-back |
| GET | `/api/menu/recommendations?food_type=&category=` | Best sellers / chef's picks |
| GET | `/api/admin/support-requests` | Open call-back requests |
| GET | `/api/sessions/{sid}/eta` | Delivery time for the current cart, or why it can't be done today |
| PUT/DELETE | `/api/sessions/{sid}/schedule` `{date, time}` | Book a later delivery (advance / bulk orders) |
| PATCH | `/api/admin/orders/{id}/status`, `/api/admin/menu/{id}/availability`, `/api/admin/menu/{id}/capacity` | Restaurant operations |
| GET/PATCH | `/api/admin/branches[/{id}]` | Branch hours, holidays, radius, active |
| GET | `/api/admin/kitchen/{branch_id}?on=YYYY-MM-DD` | Kitchen bookings and remaining capacity per dish |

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
#   F o o d _ o r d e r _ A g e n t 
 
 