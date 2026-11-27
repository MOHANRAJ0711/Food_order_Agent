"""Kitchen scheduling: opening hours, per-dish batch capacity, the station
timeline (so simultaneous orders queue fairly), ETA planning and advance / bulk
bookings. Every time the agent quotes comes from here, never from the LLM.

Capacity model, per branch and dish:
- a batch of up to `batch_size` portions takes `preparation_time` minutes;
  `stations` batches cook in parallel, so at most `stations * batch_size`
  portions of the dish can be on the stove at any moment;
- `daily_capacity` portions can be sold for any one day without notice;
- larger orders need notice: `advance_portions_per_day` extra portions can be
  arranged per day of notice (1000 biryani at 100/day = 10 days), up to
  `max_bulk_per_day` on any single date.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Branch, MenuItem, Order, OrderStatus, ProductionBooking
from app.services.errors import ValidationError


# ---------------------------------------------------------------- time helpers
def current_time() -> datetime:
    """The clock. Tests monkeypatch this to freeze time."""
    return datetime.now(timezone.utc)


@lru_cache
def shop_tz() -> ZoneInfo:
    return ZoneInfo(get_settings().shop_timezone)


def aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def to_local(dt: datetime) -> datetime:
    return aware(dt).astimezone(shop_tz())


def fmt_time(dt: datetime) -> str:
    local = to_local(dt)
    return local.strftime("%I:%M %p").lstrip("0")


def fmt_date(d: date | datetime) -> str:
    if isinstance(d, datetime):
        d = to_local(d).date()
    return f"{d.strftime('%A')}, {d.day} {d.strftime('%B %Y')}"


def fmt_when(dt: datetime, now: datetime | None = None) -> str:
    """'3:10 PM today', '10:00 AM tomorrow', '1:00 PM on Sunday, 6 December 2026'."""
    now = now or current_time()
    d, today = to_local(dt).date(), to_local(now).date()
    if d == today:
        return f"{fmt_time(dt)} today"
    if d == today + timedelta(days=1):
        return f"{fmt_time(dt)} tomorrow"
    return f"{fmt_time(dt)} on {fmt_date(d)}"


def _hm(text: str) -> time:
    hours, minutes = (int(x) for x in (text or "00:00").split(":"))
    return time(hours, minutes)


def _at(d: date, t: time) -> datetime:
    return datetime.combine(d, t, tzinfo=shop_tz()).astimezone(timezone.utc)


def day_bounds(branch: Branch, d: date) -> tuple[datetime, datetime]:
    """Opening and closing instants (UTC) of a branch on a shop-local date."""
    return _at(d, _hm(branch.open_time)), _at(d, _hm(branch.close_time))


def is_closed_date(branch: Branch, d: date) -> bool:
    return d.isoformat() in (branch.closed_dates or [])


def next_opening(branch: Branch, now: datetime) -> datetime:
    """The next moment the branch opens (today if it hasn't opened yet)."""
    d = to_local(now).date()
    for offset in range(0, 60):
        day = d + timedelta(days=offset)
        if is_closed_date(branch, day):
            continue
        opens, _ = day_bounds(branch, day)
        if opens > now:
            return opens
    return day_bounds(branch, d + timedelta(days=1))[0]


_TIME_RE = re.compile(r"^\s*(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?\s*$", re.IGNORECASE)


def parse_local_datetime(date_text: str, time_text: str, now: datetime | None = None) -> datetime:
    """Shop-local date + time words -> aware UTC datetime. Accepts YYYY-MM-DD, DD-MM-YYYY,
    DD/MM/YYYY, 'today', 'tomorrow' and times like 13:30, 1:30 pm, 7pm."""
    now = now or current_time()
    today = to_local(now).date()
    raw_date = (date_text or "").strip().lower()
    if raw_date in {"today", "tonight"}:
        d = today
    elif raw_date == "tomorrow":
        d = today + timedelta(days=1)
    else:
        d = None
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y"):
            try:
                d = datetime.strptime(raw_date, fmt).date()
                break
            except ValueError:
                continue
        if d is None:
            raise ValidationError("Date must look like 2026-12-06 (or say today / tomorrow).", code="invalid_schedule")
    m = _TIME_RE.match(time_text or "")
    if not m:
        raise ValidationError("Time must look like 13:30 or 1:30 pm.", code="invalid_schedule")
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    meridiem = (m.group(3) or "").lower().replace(".", "")
    if meridiem == "pm" and hour < 12:
        hour += 12
    elif meridiem == "am" and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValidationError("That isn't a valid time.", code="invalid_schedule")
    return _at(d, time(hour, minute))


# ---------------------------------------------------------------- opening hours
def shop_status(branch: Branch, now: datetime | None = None) -> dict:
    now = now or current_time()
    today = to_local(now).date()
    opens, closes = day_bounds(branch, today)
    if is_closed_date(branch, today):
        reason = "holiday"
    elif now < opens:
        reason = "not_open_yet"
    elif now >= closes:
        reason = "closed_for_today"
    else:
        reason = None
    status = {
        "branch_id": branch.branch_id,
        "branch": branch.name,
        "city": branch.city,
        "open_now": reason is None,
        "hours": f"{fmt_time(opens)} to {fmt_time(closes)}",
        "now": fmt_time(now),
    }
    if reason is None:
        status["closes_at"] = fmt_time(closes)
        status["minutes_until_close"] = int((closes - now).total_seconds() // 60)
    else:
        nxt = next_opening(branch, now)
        status.update(reason=reason, opens_at=fmt_when(nxt, now), opens_at_iso=nxt.isoformat())
    return status


def ensure_open(branch: Branch, now: datetime) -> None:
    status = shop_status(branch, now)
    if status["open_now"]:
        return
    messages = {
        "holiday": "Our {city} kitchen is closed today.",
        "not_open_yet": "Our {city} kitchen hasn't opened yet.",
        "closed_for_today": "Our {city} kitchen has closed for today.",
    }
    raise ValidationError(
        messages[status["reason"]].format(city=branch.city) + f" We take orders again from {status['opens_at']}. "
        "Apologise kindly, give this reason and when they can order, and keep their cart.",
        code="shop_closed",
        reason=status["reason"],
        opens_at=status["opens_at"],
        hours=status["hours"],
        branch=branch.name,
    )


# ---------------------------------------------------------------- capacity maths
def portions_on_stove(item: MenuItem) -> int:
    return max(1, (item.batch_size or 1) * (item.stations or 1))


def cook_breakdown(item: MenuItem, quantity: int) -> dict:
    batches = math.ceil(quantity / max(1, item.batch_size or 1))
    rounds = math.ceil(batches / max(1, item.stations or 1))
    return {"batches": batches, "rounds": rounds, "cook_minutes": rounds * max(1, item.preparation_time or 1)}


def cook_minutes(item: MenuItem, quantity: int) -> int:
    return cook_breakdown(item, quantity)["cook_minutes"]


def lead_days(item: MenuItem, quantity: int) -> int:
    return max(1, math.ceil(quantity / max(1, item.advance_portions_per_day or 1)))


def _live_bookings(db: Session, branch_id: int, food_id: int, after: datetime) -> list[ProductionBooking]:
    stmt = (
        select(ProductionBooking)
        .join(Order, Order.order_id == ProductionBooking.order_id)
        .where(
            ProductionBooking.branch_id == branch_id,
            ProductionBooking.food_id == food_id,
            ProductionBooking.ready_at > after,
            ProductionBooking.is_bulk.is_(False),  # bulk orders get extra cooks & vessels arranged with notice
            Order.order_status.notin_(OrderStatus.NOT_COOKED),
        )
    )
    return list(db.scalars(stmt))


def booked_on(db: Session, branch_id: int, food_id: int, d: date, bulk: bool | None = None) -> int:
    """Portions booked on a date. bulk=False: only normal orders (they use the daily
    capacity); bulk=True: only advance bulk orders (cooked by extra staff arranged
    with notice); None: everything (checked against max_bulk_per_day)."""
    stmt = (
        select(func.coalesce(func.sum(ProductionBooking.quantity), 0))
        .join(Order, Order.order_id == ProductionBooking.order_id)
        .where(
            ProductionBooking.branch_id == branch_id,
            ProductionBooking.food_id == food_id,
            ProductionBooking.production_date == d,
            Order.order_status.notin_(OrderStatus.NOT_COOKED),
        )
    )
    if bulk is not None:
        stmt = stmt.where(ProductionBooking.is_bulk.is_(bulk))
    return int(db.scalar(stmt) or 0)


def remaining_on(db: Session, branch_id: int, item: MenuItem, d: date) -> int:
    """Normal (no-notice) portions still available on a date."""
    normal = booked_on(db, branch_id, item.food_id, d, bulk=False)
    total = booked_on(db, branch_id, item.food_id, d)
    return max(0, min((item.daily_capacity or 0) - normal, (item.max_bulk_per_day or 0) - total))


def earliest_slot(db: Session, branch_id: int, item: MenuItem, quantity: int, not_before: datetime) -> datetime:
    """First start time >= not_before at which this dish's stoves have room for the
    order for its whole cooking window. Load only drops when a booking finishes,
    so the candidates are `not_before` and every later booking end."""
    capacity = portions_on_stove(item)
    usage = min(quantity, capacity)
    minutes = timedelta(minutes=cook_minutes(item, quantity))
    bookings = [(aware(b.start_at), aware(b.ready_at), min(b.quantity, capacity))
                for b in _live_bookings(db, branch_id, item.food_id, not_before)]
    candidates = sorted({not_before, *(end for _, end, _ in bookings if end > not_before)})
    for start in candidates:
        end = start + minutes
        load = sum(u for b_start, b_end, u in bookings if b_start < end and b_end > start)
        if load + usage <= capacity:
            return start
    return candidates[-1]


def _fits_at(db: Session, branch_id: int, item: MenuItem, quantity: int, start: datetime) -> bool:
    capacity = portions_on_stove(item)
    end = start + timedelta(minutes=cook_minutes(item, quantity))
    load = sum(min(b.quantity, capacity) for b in _live_bookings(db, branch_id, item.food_id, start)
               if aware(b.start_at) < end)
    return load + min(quantity, capacity) <= capacity


def _line_ok_on(db: Session, branch: Branch, item: MenuItem, quantity: int, d: date, today: date) -> tuple[bool, bool]:
    """(possible on date d, needs bulk/advance capacity)."""
    if quantity <= remaining_on(db, branch.branch_id, item, d):
        return True, False
    total = booked_on(db, branch.branch_id, item.food_id, d)
    days_notice = (d - today).days
    if days_notice >= lead_days(item, quantity) and total + quantity <= (item.max_bulk_per_day or 0):
        return True, True
    return False, False


def earliest_date(db: Session, branch: Branch, lines: list[tuple[MenuItem, int]], start: date, today: date) -> date:
    for item, qty in lines:
        if qty > (item.max_bulk_per_day or 0):
            raise ValidationError(
                f"{qty} {item.food_name} is more than our kitchen can make in a single day "
                f"(the most is {item.max_bulk_per_day}). Suggest splitting it across days or reducing it.",
                code="exceeds_daily_maximum", food_name=item.food_name, quantity=qty,
                max_per_day=item.max_bulk_per_day,
            )
    limit = today + timedelta(days=get_settings().max_advance_days)
    d = start
    while d <= limit:
        if not is_closed_date(branch, d) and all(_line_ok_on(db, branch, i, q, d, today)[0] for i, q in lines):
            return d
        d += timedelta(days=1)
    raise ValidationError(
        "We're fully booked for that quantity for the next couple of months. Suggest a smaller quantity.",
        code="schedule_not_available",
    )


# ---------------------------------------------------------------- planning
@dataclass
class PlannedLine:
    item: MenuItem
    quantity: int
    start_at: datetime
    ready_at: datetime
    queue_wait_minutes: int
    is_bulk: bool = False

    def to_dict(self) -> dict:
        b = cook_breakdown(self.item, self.quantity)
        return {
            "food_id": self.item.food_id,
            "food_name": self.item.food_name,
            "quantity": self.quantity,
            "batches": b["batches"],
            "batch_size": self.item.batch_size,
            "stations": self.item.stations,
            "minutes_per_batch": self.item.preparation_time,
            "cook_minutes": b["cook_minutes"],
            "queue_wait_minutes": self.queue_wait_minutes,
            "starts_at": fmt_time(self.start_at),
            "ready_at": fmt_time(self.ready_at),
            "is_bulk": self.is_bulk,
        }


@dataclass
class Plan:
    branch: Branch
    order_type: str  # asap | scheduled
    lines: list[PlannedLine]
    distance_km: float
    travel_minutes: int
    packing_minutes: int
    kitchen_start_at: datetime
    kitchen_ready_at: datetime
    delivery_at: datetime
    now: datetime
    area: str | None = None
    notes: list[str] = field(default_factory=list)
    pickup: bool = False  # takeaway: delivery_at means "ready to collect"

    @property
    def is_bulk(self) -> bool:
        return any(line.is_bulk for line in self.lines)

    def minutes_from_now(self) -> int:
        return max(0, math.ceil((self.delivery_at - self.now).total_seconds() / 60))

    def explanation(self) -> str:
        parts = []
        for line in self.lines:
            b = cook_breakdown(line.item, line.quantity)
            batch_txt = "1 batch" if b["batches"] == 1 else f"{b['batches']} batches"
            text = f"{line.quantity} {line.item.food_name}: {batch_txt}, about {b['cook_minutes']} minutes of cooking"
            if line.queue_wait_minutes > 0 and self.order_type == "asap":
                text += f" (starts in about {line.queue_wait_minutes} minutes because the kitchen is busy with other orders)"
            parts.append(text)
        if self.pickup:
            parts.append(f"plus {self.packing_minutes} minutes packing; collect it from our {self.branch.city} kitchen "
                         f"({self.branch.address})")
            when = fmt_when(self.delivery_at, self.now)
            parts.append(f"ready for pickup around {when}" if self.order_type == "asap"
                         else f"scheduled to be ready for pickup at {when}")
            return "; ".join(parts) + "."
        where = self.area or "your area"
        parts.append(f"{where} is about {self.distance_km:.0f} km from our {self.branch.city} kitchen, "
                     f"about {self.travel_minutes} minutes on the road plus {self.packing_minutes} minutes packing")
        if self.order_type == "asap":
            parts.append(f"so it should reach you around {fmt_when(self.delivery_at, self.now)} "
                         f"(about {self.minutes_from_now()} minutes)")
        else:
            parts.append(f"scheduled delivery at {fmt_when(self.delivery_at, self.now)}; "
                         f"the kitchen starts cooking at {fmt_when(self.kitchen_start_at, self.now)}")
        return "; ".join(parts) + "."

    def to_dict(self) -> dict:
        return {
            "order_type": self.order_type,
            "fulfilment": "takeaway" if self.pickup else "delivery",
            "branch_id": self.branch.branch_id,
            "branch": self.branch.name,
            "branch_city": self.branch.city,
            "area": self.area,
            "distance_km": round(self.distance_km, 1),
            "travel_minutes": self.travel_minutes,
            "packing_minutes": self.packing_minutes,
            "dishes": [line.to_dict() for line in self.lines],
            "kitchen_start_at": self.kitchen_start_at.isoformat(),
            "kitchen_ready_at": self.kitchen_ready_at.isoformat(),
            "delivery_at": self.delivery_at.isoformat(),
            "delivery_time": fmt_when(self.delivery_at, self.now),
            "minutes_from_now": self.minutes_from_now(),
            "is_bulk": self.is_bulk,
            "explanation": self.explanation(),
            **({"notes": self.notes} if self.notes else {}),
        }


def _advance_booking_error(db: Session, branch: Branch, lines: list[tuple[MenuItem, int]], needing: list[dict],
                           now: datetime, travel: int) -> ValidationError:
    today = to_local(now).date()
    d = earliest_date(db, branch, lines, today + timedelta(days=1), today)
    opens, _ = day_bounds(branch, d)
    slowest = max(cook_minutes(i, q) for i, q in lines)
    earliest_delivery = opens + timedelta(minutes=slowest + get_settings().packing_minutes + travel)
    per_dish = []
    for n in needing:
        item, qty = n["item"], n["quantity"]
        per_dish.append({
            "food_name": item.food_name,
            "quantity": qty,
            "max_today": n["remaining"],
            "daily_capacity": item.daily_capacity,
            "notice_days_needed": lead_days(item, qty) if qty > (item.daily_capacity or 0) else 1,
            "advance_portions_per_day": item.advance_portions_per_day,
        })
    lead = (d - today).days
    first = per_dish[0]
    reason = (f"{first['quantity']} {first['food_name']} is more than we can make today "
              f"(we can still make {first['max_today']} today)")
    if first["quantity"] > (first["daily_capacity"] or 0):
        reason += (f"; for a big order like this we need about {first['notice_days_needed']} days' notice to arrange "
                   f"cooks and ingredients ({first['advance_portions_per_day']} extra portions per day of notice)")
    return ValidationError(
        reason + f". The earliest we can deliver the whole order is {fmt_date(d)}. Apologise kindly, explain this, "
        "offer that date (or the quantity possible today) and ask which they prefer.",
        code="needs_advance_booking",
        earliest_date=d.isoformat(),
        earliest_date_text=fmt_date(d),
        notice_days=lead,
        earliest_delivery_time=fmt_time(earliest_delivery),
        dishes=per_dish,
        max_today=first["max_today"] if len(per_dish) == 1 else None,
    )


def plan_order(db: Session, branch: Branch, lines: list[tuple[MenuItem, int]], distance_km: float,
               travel: int, now: datetime | None = None, scheduled_for: datetime | None = None,
               area: str | None = None, pickup: bool = False) -> Plan:
    """Work out when an order can be cooked and delivered, or raise a ServiceError
    explaining why it can't (closed, too close to closing, needs advance booking...)."""
    if not lines:
        raise ValidationError("The cart is empty.", code="cart_empty")
    s = get_settings()
    now = aware(now or current_time())
    packing = s.packing_minutes
    today = to_local(now).date()

    if scheduled_for is None:
        ensure_open(branch, now)
        needing = []
        for item, qty in lines:
            remaining = remaining_on(db, branch.branch_id, item, today)
            if qty > remaining:
                needing.append({"item": item, "quantity": qty, "remaining": remaining})
        if needing:
            raise _advance_booking_error(db, branch, lines, needing, now, travel)

        planned = []
        accept_at = now + timedelta(minutes=s.order_accept_minutes)  # ticket accepted; cancel window
        for item, qty in lines:
            start = earliest_slot(db, branch.branch_id, item, qty, accept_at)
            ready = start + timedelta(minutes=cook_minutes(item, qty))
            wait = max(0, math.ceil((start - accept_at).total_seconds() / 60))  # time spent queueing for the stove
            planned.append(PlannedLine(item, qty, start, ready, wait))
        kitchen_ready = max(p.ready_at for p in planned)
        delivery_at = kitchen_ready + timedelta(minutes=packing + travel)
        _, closes = day_bounds(branch, today)
        if delivery_at > closes:
            raise _too_close_error(branch, planned, now, delivery_at, closes, packing, travel, pickup)
        return Plan(branch, "asap", planned, distance_km, travel, packing,
                    min(p.start_at for p in planned), kitchen_ready, delivery_at, now, area, pickup=pickup)

    # ------------------------------------------------ scheduled delivery
    if not s.allow_prebook_when_closed:
        ensure_open(branch, now)
    scheduled_for = aware(scheduled_for)
    d = to_local(scheduled_for).date()
    if scheduled_for <= now:
        raise ValidationError("That time has already passed. Ask for a future date and time.", code="invalid_schedule")
    if (d - today).days > s.max_advance_days:
        raise ValidationError(f"We take bookings up to {s.max_advance_days} days ahead only.",
                              code="invalid_schedule", latest_date=(today + timedelta(days=s.max_advance_days)).isoformat())
    if is_closed_date(branch, d):
        nxt = next_opening(branch, _at(d, time(23, 59)))
        raise ValidationError(f"Our {branch.city} kitchen is closed on {fmt_date(d)}.", code="invalid_schedule",
                              next_open_date=fmt_date(to_local(nxt).date()))
    opens, closes = day_bounds(branch, d)
    if scheduled_for > closes:
        raise ValidationError(
            f"We close at {fmt_time(closes)}, so the latest delivery time is {fmt_time(closes)}.",
            code="invalid_schedule", latest_delivery_time=fmt_time(closes))

    if not all(_line_ok_on(db, branch, i, q, d, today)[0] for i, q in lines):
        earliest = earliest_date(db, branch, lines, d, today)
        raise ValidationError(
            f"We can't make this order on {fmt_date(d)} (not enough notice or that day is full). "
            f"The earliest possible date is {fmt_date(earliest)}.",
            code="schedule_not_available", earliest_date=earliest.isoformat(), earliest_date_text=fmt_date(earliest))

    earliest_start = max(opens, now)
    planned, too_early = [], False
    for item, qty in lines:
        cook = timedelta(minutes=cook_minutes(item, qty))
        desired = scheduled_for - timedelta(minutes=travel + packing) - cook
        if desired >= earliest_start and _fits_at(db, branch.branch_id, item, qty, desired):
            start = desired
        else:
            start = earliest_slot(db, branch.branch_id, item, qty, earliest_start)
            if start > desired:
                too_early = True
        bulk = _line_ok_on(db, branch, item, qty, d, today)[1]
        planned.append(PlannedLine(item, qty, start, start + cook, 0, bulk))
    if too_early:
        possible = max(p.ready_at for p in planned) + timedelta(minutes=packing + travel)
        if possible > closes:
            raise ValidationError(
                f"There isn't enough cooking time left on {fmt_date(d)} for this order. Suggest the next day.",
                code="schedule_not_available")
        raise ValidationError(
            f"Cooking and delivery need more time: the earliest we can deliver on {fmt_date(d)} is "
            f"{fmt_time(possible)}.",
            code="invalid_schedule", earliest_delivery_time=fmt_time(possible),
            earliest_delivery_at=possible.isoformat())
    return Plan(branch, "scheduled", planned, distance_km, travel, packing,
                min(p.start_at for p in planned), max(p.ready_at for p in planned), scheduled_for, now, area,
                pickup=pickup)


def _too_close_error(branch: Branch, planned: list[PlannedLine], now: datetime, delivery_at: datetime,
                     closes: datetime, packing: int, travel: int, pickup: bool = False) -> ValidationError:
    fits = [p.item.food_name for p in planned
            if p.ready_at + timedelta(minutes=packing + travel) <= closes]
    last_order = now - (delivery_at - closes)
    details = {
        "would_deliver_at": fmt_time(delivery_at),
        "closes_at": fmt_time(closes),
        "opens_at": fmt_when(next_opening(branch, now), now),
        "items_that_fit": fits if len(fits) < len(planned) else [],
    }
    if last_order > now - timedelta(hours=6):
        details["last_order_time_for_this_order"] = fmt_time(last_order)
    message = (f"We close at {fmt_time(closes)}, but this order would only "
               f"{'be ready for pickup' if pickup else 'reach the customer'} around "
               f"{fmt_time(delivery_at)}, so we can't take it tonight. Apologise kindly and respectfully, explain "
               f"this reason, and tell them we take orders again from {details['opens_at']}.")
    if details["items_that_fit"]:
        message += f" You may gently offer just these, which can still arrive in time: {', '.join(fits)}."
    return ValidationError(message, code="too_close_to_closing", **details)


# ---------------------------------------------------------------- booking & reporting
def book(db: Session, order: Order, plan: Plan) -> None:
    for line in plan.lines:
        order.bookings.append(ProductionBooking(
            branch_id=plan.branch.branch_id,
            food_id=line.item.food_id,
            quantity=line.quantity,
            production_date=to_local(line.start_at).date(),
            start_at=line.start_at,
            ready_at=line.ready_at,
            is_bulk=line.is_bulk,
        ))


def capacity_note(db: Session, branch_id: int | None, item: MenuItem, quantity: int,
                  now: datetime | None = None) -> str | None:
    """A heads-up for the agent when a cart quantity is beyond today's capacity."""
    if not branch_id:
        return None
    branch = db.get(Branch, branch_id)
    if branch is None:
        return None
    now = now or current_time()
    remaining = remaining_on(db, branch_id, item, to_local(now).date())
    if quantity <= remaining:
        return None
    return (f"Today we can make only {remaining} more {item.food_name}. {quantity} needs advance booking "
            f"(about {lead_days(item, quantity) if quantity > (item.daily_capacity or 0) else 1} days' notice). "
            "Mention this kindly before going further.")


def kitchen_load(db: Session, branch: Branch, d: date) -> dict:
    items = list(db.scalars(select(MenuItem).order_by(MenuItem.food_id)))
    dishes = []
    for item in items:
        bookings = db.scalars(
            select(ProductionBooking).join(Order, Order.order_id == ProductionBooking.order_id).where(
                ProductionBooking.branch_id == branch.branch_id,
                ProductionBooking.food_id == item.food_id,
                ProductionBooking.production_date == d,
                Order.order_status.notin_(OrderStatus.NOT_COOKED),
            ).order_by(ProductionBooking.start_at)
        ).all()
        booked = sum(b.quantity for b in bookings)
        if not booked:
            continue
        dishes.append({
            "food_id": item.food_id, "food_name": item.food_name, "booked": booked,
            "daily_capacity": item.daily_capacity, "remaining_normal": remaining_on(db, branch.branch_id, item, d),
            "bulk_booked": sum(b.quantity for b in bookings if b.is_bulk),
            "max_bulk_per_day": item.max_bulk_per_day,
            "timeline": [{"order_id": b.order_id, "quantity": b.quantity, "start": fmt_time(b.start_at),
                          "ready": fmt_time(b.ready_at), "bulk": b.is_bulk} for b in bookings],
        })
    return {"ok": True, "branch": branch.name, "date": d.isoformat(), "dishes": dishes,
            "status": shop_status(branch)}
