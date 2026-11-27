"""Branches, delivery radius, kitchen capacity, concurrent orders, bulk / advance
orders and opening hours. The clock is frozen (see conftest.Clock): by default
Thursday 26 Nov 2026, 1:00 PM IST; branches open 10:00-23:00."""
import dataclasses
import os
import threading
import uuid
from datetime import date

import pytest
from sqlalchemy import select

from app.database import SessionLocal, upgrade_schema
from app.models import Branch, MenuItem, OrderStatus
from app.services import (
    cart_service,
    customer_service,
    kitchen_service,
    location_service,
    order_service,
    session_service,
)
from app.services.errors import ConflictError, ServiceError, ValidationError
from tests.conftest import food_id

TODAY = date(2026, 11, 26)


# ------------------------------------------------------------------ helpers
def new_session(db, area="Tambaram", items=(("Chicken Biryani", 2),)):
    s = session_service.get_or_create_session(db, uuid.uuid4().hex)
    db.commit()
    for name, qty in items:
        cart_service.add_to_cart(db, s, quantity=qty, food_id=food_id(db, name))
    res = customer_service.set_delivery_details(
        db, s, name="Kavya", phone=f"98{uuid.uuid4().int % 10**8:08d}", address="12 Temple Street", area=area)
    assert res["ok"], res
    return s


def place(db, s):
    staged = order_service.prepare_order(db, s)
    return order_service.place_order(db, s.session_id, staged["confirmation_token"])["order"]


def error_of(fn, *args, **kwargs) -> ServiceError:
    with pytest.raises(ServiceError) as exc:
        fn(*args, **kwargs)
    return exc.value


def travel(area):
    with SessionLocal() as db:  # closed promptly: an open transaction would block the next test's drop_all
        return location_service.resolve_and_route(db, area).travel_minutes


# ------------------------------------------------------------------ location
@pytest.mark.parametrize("text,area", [
    ("600045", "Tambaram"), ("No 4, 2nd street, Thambaram West, Chennai", "Tambaram"),
    ("tnagar", "T. Nagar"), ("Kovai Pudur", "Kovaipudur"), ("near Fairlands bus stop, Salem", "Fairlands"),
])
def test_resolve_locality(db, text, area):
    assert location_service.resolve_locality(db, text).name == area


def test_ambiguous_and_unknown_area(db):
    exc = error_of(location_service.resolve_locality, db, "Pudur")
    assert exc.code == "ambiguous_area" and len(exc.details["candidates"]) == 2
    exc = error_of(location_service.resolve_locality, db, "Gandhi Nagar")
    assert exc.code == "area_not_recognised" and exc.details["sample_areas"]
    assert error_of(location_service.resolve_locality, db, "   ").code == "area_missing"


@pytest.mark.parametrize("area,inside", [
    ("Namakkal", True), ("Chengalpattu", True), ("Tiruppur", True),
    ("Attur", False), ("Ooty", False), ("Kanchipuram", False), ("Dharmapuri", False),
])
def test_radius_edges(db, area, inside):
    if inside:
        assert location_service.resolve_and_route(db, area).distance_km <= 50
    else:
        exc = error_of(location_service.resolve_and_route, db, area)
        assert exc.code == "out_of_service_area" and exc.details["distance_km"] > 50


def test_routes_to_nearest_branch(db):
    assert location_service.resolve_and_route(db, "Pollachi").branch.city == "Coimbatore"
    assert location_service.resolve_and_route(db, "Yercaud").branch.city == "Salem"


def test_address_auto_resolves_area_and_out_of_area_is_reported(db, session):
    res = customer_service.set_delivery_details(db, session, name="Arun", phone="9000000001",
                                                address="3 Lake Road, Adyar, Chennai")
    assert res["complete"] and res["details"]["area"] == "Adyar"
    res = customer_service.set_delivery_details(db, session, address="5 Charring Cross, Ooty")
    assert res["ok"] is False and res["error"] == "out_of_service_area"
    assert "area" in res["missing_required_fields"]


# ------------------------------------------------------------------ cooking maths
@pytest.mark.parametrize("qty,batches,minutes", [(1, 1, 25), (40, 1, 25), (50, 2, 25), (80, 2, 25),
                                                 (81, 3, 50), (200, 5, 75), (1000, 25, 325)])
def test_cook_breakdown_biryani(db, qty, batches, minutes):
    item = db.get(MenuItem, food_id(db, "Chicken Biryani"))
    b = kitchen_service.cook_breakdown(item, qty)
    assert (b["batches"], b["cook_minutes"]) == (batches, minutes)


def test_lead_days(db):
    item = db.get(MenuItem, food_id(db, "Chicken Biryani"))
    assert kitchen_service.lead_days(item, 1000) == 10
    assert kitchen_service.lead_days(item, 250) == 3
    assert kitchen_service.lead_days(item, 5) == 1


# ------------------------------------------------------------------ scenario 1: simple ETA
def test_simple_asap_eta_is_explained(db):
    s = new_session(db)
    timing = order_service.estimate_time(db, s)["timing"]
    assert timing["order_type"] == "asap" and timing["branch_city"] == "Chennai"
    assert timing["minutes_from_now"] == 2 + 25 + 5 + travel("Tambaram")  # accept + cook + pack + road
    assert "Chicken Biryani" in timing["explanation"] and "Tambaram" in timing["explanation"]
    order = place(db, s)
    assert order["status"] == OrderStatus.CONFIRMED and order["area"] == "Tambaram"
    assert order["timing"] and order["estimated_delivery_time"].endswith("today")


# ------------------------------------------------------------------ scenario 2: concurrent orders
def test_second_big_order_queues_behind_first(db):
    a = new_session(db, items=(("Chicken Biryani", 50),))
    b = new_session(db, items=(("Chicken Biryani", 50),))
    first = place(db, a)
    second = place(db, b)
    gap = (kitchen_service.aware(order_service._load_order(db, second["order_id"]).kitchen_ready_at)
           - kitchen_service.aware(order_service._load_order(db, first["order_id"]).kitchen_ready_at))
    assert gap.total_seconds() / 60 == 25  # B's pot starts when A's comes off the stove
    assert "busy" in order_service._load_order(db, second["order_id"]).timing_breakdown["explanation"]


def test_small_order_shares_the_stove(db):
    place(db, new_session(db, items=(("Chicken Biryani", 50),)))
    timing = order_service.estimate_time(db, new_session(db, items=(("Chicken Biryani", 10),)))["timing"]
    assert timing["dishes"][0]["queue_wait_minutes"] == 0  # 50 + 10 fits in 2 pots of 40


def test_later_bulk_window_does_not_block_earlier_order(db, clock):
    big = new_session(db, items=(("Chicken Biryani", 1000),))
    clock.set(2026, 11, 26, 13)
    order_service.schedule_delivery(db, big, kitchen_service.parse_local_datetime("2026-12-06", "21:00"))
    place(db, big)
    clock.set(2026, 12, 6, 10, 30)  # bulk cooking starts ~3:29 PM that day
    timing = order_service.estimate_time(db, new_session(db, items=(("Chicken Biryani", 5),)))["timing"]
    assert timing["dishes"][0]["queue_wait_minutes"] == 0


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL", "").startswith("postgresql"),
                    reason="row locks need PostgreSQL")
def test_parallel_confirmations_are_serialised():
    sessions, results = [], []
    with SessionLocal() as db:
        for _ in range(2):
            s = new_session(db, items=(("Chicken Biryani", 60),))
            sessions.append((s.session_id, order_service.prepare_order(db, s)["confirmation_token"]))

    def confirm(sid, token):
        with SessionLocal() as db:
            try:
                results.append(order_service.place_order(db, sid, token)["order"])
            except ConflictError as exc:
                results.append(exc.code)

    threads = [threading.Thread(target=confirm, args=pair) for pair in sessions]
    [t.start() for t in threads]
    [t.join() for t in threads]
    placed = [r for r in results if isinstance(r, dict)]
    # Either both placed one after the other, or the second was asked to re-confirm the later time.
    assert len(placed) == 2 and placed[0]["kitchen_ready_at"] != placed[1]["kitchen_ready_at"] or \
        "schedule_changed" in results


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL", "").startswith("postgresql"),
                    reason="row locks need PostgreSQL")
def test_parallel_duplicate_token_creates_one_order():
    """Regression: calculate_bill used to commit inside place_order, releasing the
    session lock, so a double-click / refresh could create several orders."""
    with SessionLocal() as db:
        s = new_session(db)
        sid, token = s.session_id, order_service.prepare_order(db, s)["confirmation_token"]
    ids = []

    def confirm():
        with SessionLocal() as db:
            ids.append(order_service.place_order(db, sid, token)["order"]["order_id"])

    threads = [threading.Thread(target=confirm) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(ids) == 3 and len(set(ids)) == 1


# ------------------------------------------------------------------ scenarios 3, 4, 19: bulk orders
def test_1000_biryani_today_needs_10_days(db):
    s = new_session(db, items=(("Chicken Biryani", 1000),))
    exc = error_of(order_service.prepare_order, db, s)
    assert exc.code == "needs_advance_booking"
    assert exc.details["earliest_date"] == "2026-12-06" and exc.details["notice_days"] == 10
    assert exc.details["max_today"] == 300 and exc.details["dishes"][0]["notice_days_needed"] == 10

    # too soon: 9 days' notice
    exc = error_of(order_service.schedule_delivery, db, s, kitchen_service.parse_local_datetime("2026-12-05", "20:00"))
    assert exc.code == "schedule_not_available" and exc.details["earliest_date"] == "2026-12-06"
    # scenario 19: 1 PM is too early for 325 minutes of cooking after a 10 AM opening
    exc = error_of(order_service.schedule_delivery, db, s, kitchen_service.parse_local_datetime("2026-12-06", "13:00"))
    assert exc.code == "invalid_schedule" and exc.details["earliest_delivery_time"] == "4:31 PM"

    order_service.schedule_delivery(db, s, kitchen_service.parse_local_datetime("2026-12-06", "6 pm"))
    order = place(db, s)
    assert order["status"] == OrderStatus.SCHEDULED and order["order_type"] == "scheduled"
    assert kitchen_service.booked_on(db, 1, food_id(db, "Chicken Biryani"), date(2026, 12, 6)) == 1000
    assert kitchen_service.booked_on(db, 1, food_id(db, "Chicken Biryani"), TODAY) == 0


def test_full_date_pushes_earliest_date(db):
    db.get(MenuItem, food_id(db, "Chicken Biryani")).max_bulk_per_day = 1500
    db.commit()
    first = new_session(db, items=(("Chicken Biryani", 1000),))
    order_service.schedule_delivery(db, first, kitchen_service.parse_local_datetime("2026-12-06", "20:00"))
    place(db, first)
    exc = error_of(order_service.prepare_order, db, new_session(db, items=(("Chicken Biryani", 1000),)))
    assert exc.details["earliest_date"] == "2026-12-07"


def test_more_than_a_day_can_make(db):
    exc = error_of(order_service.prepare_order, db, new_session(db, items=(("Chicken Biryani", 2500),)))
    assert exc.code == "exceeds_daily_maximum" and exc.details["max_per_day"] == 2000


# ------------------------------------------------------------------ scenario 5: today is full
def test_today_full_offers_tomorrow(db):
    place(db, new_session(db, items=(("Chicken Biryani", 150),)))
    exc = error_of(order_service.prepare_order, db,
                   new_session(db, items=(("Chicken Biryani", 300), ("Butter Naan", 2))))
    assert exc.code == "needs_advance_booking"
    assert exc.details["earliest_date"] == "2026-11-27" and exc.details["max_today"] == 150


def test_cart_warns_early_about_capacity(db):
    s = new_session(db, items=())
    res = cart_service.add_to_cart(db, s, quantity=400, food_id=food_id(db, "Chicken Biryani"))
    assert "only 300" in res["capacity_note"]


# ------------------------------------------------------------------ scenarios 6-10: opening hours
def test_too_close_to_closing(db, clock):
    s = new_session(db)  # Tambaram, ~61 min away
    clock.at(22, 40)
    exc = error_of(order_service.prepare_order, db, s)
    assert exc.code == "too_close_to_closing"
    assert exc.details["closes_at"] == "11:00 PM" and exc.details["opens_at"] == "10:00 AM tomorrow"
    assert "can't take it" in exc.message


def test_quick_nearby_order_accepted_near_closing(db, clock):
    s = new_session(db, area="Adyar", items=(("Coca-Cola", 1), ("Gulab Jamun", 1)))
    clock.at(22, 30)
    assert order_service.estimate_time(db, s)["timing"]["minutes_from_now"] < 30


def test_items_that_fit_are_offered(db, clock):
    s = new_session(db, area="Adyar", items=(("Chicken Biryani", 2), ("Coca-Cola", 1)))
    clock.at(22, 30)
    exc = error_of(order_service.estimate_time, db, s)
    assert exc.code == "too_close_to_closing" and exc.details["items_that_fit"] == ["Coca-Cola"]


@pytest.mark.parametrize("hour,minute,reason,opens", [
    (23, 15, "closed_for_today", "10:00 AM tomorrow"), (8, 30, "not_open_yet", "10:00 AM today"),
    (23, 0, "closed_for_today", "10:00 AM tomorrow"),
])
def test_shop_closed(db, clock, hour, minute, reason, opens):
    s = new_session(db)
    clock.at(hour, minute)
    exc = error_of(order_service.prepare_order, db, s)
    assert exc.code == "shop_closed" and exc.details["reason"] == reason and exc.details["opens_at"] == opens


def test_holiday(db):
    branch = db.get(Branch, 1)
    branch.closed_dates = ["2026-11-26"]
    db.commit()
    exc = error_of(order_service.prepare_order, db, new_session(db))
    assert exc.details["reason"] == "holiday" and exc.details["opens_at"] == "10:00 AM tomorrow"
    # other branches are unaffected
    assert order_service.estimate_time(db, new_session(db, area="Peelamedu"))["ok"]


def test_closing_rechecked_at_confirmation(db, clock):
    s = new_session(db, area="Adyar")
    clock.at(22, 0)
    token = order_service.prepare_order(db, s)["confirmation_token"]
    clock.at(22, 25)
    exc = error_of(order_service.place_order, db, s.session_id, token)
    assert exc.code == "too_close_to_closing"


# ------------------------------------------------------------------ scenario 11: quote went stale
def test_schedule_changed_requires_reconfirmation(db):
    slow = new_session(db, items=(("Chicken Biryani", 80),))
    token = order_service.prepare_order(db, slow)["confirmation_token"]
    place(db, new_session(db, items=(("Chicken Biryani", 80),)))  # someone else confirms first
    exc = error_of(order_service.place_order, db, slow.session_id, token)
    assert exc.code == "schedule_changed"
    assert place(db, slow)["status"] == OrderStatus.CONFIRMED  # re-quoted, re-confirmed


# ------------------------------------------------------------------ scenario 16: area change
def test_area_change_clears_schedule_and_quote(db):
    s = new_session(db, items=(("Chicken Biryani", 400),))
    order_service.schedule_delivery(db, s, kitchen_service.parse_local_datetime("2026-11-30", "19:00"))
    assert s.scheduled_for is not None
    customer_service.check_area(db, s, "Velachery")
    assert s.scheduled_for is None and s.last_quote is None and s.pending_action is None


# ------------------------------------------------------------------ scenario 17: cancellation
def test_cancel_frees_capacity(db):
    s = new_session(db, items=(("Chicken Biryani", 200),))
    order = place(db, s)
    biryani = db.get(MenuItem, food_id(db, "Chicken Biryani"))
    assert kitchen_service.remaining_on(db, 1, biryani, TODAY) == 100
    order_service.cancel_order(db, s, order["order_id"], skip_token=True)
    assert kitchen_service.remaining_on(db, 1, biryani, TODAY) == 300


def test_bulk_cancel_cutoff(db, clock):
    s = new_session(db, items=(("Chicken Biryani", 350),))  # 4 days' notice
    order_service.schedule_delivery(db, s, kitchen_service.parse_local_datetime("2026-11-30", "19:00"))
    order = place(db, s)
    assert order["cancellable"]
    clock.set(2026, 11, 30, 9)  # 10 hours before delivery
    exc = error_of(order_service.prepare_cancellation, db, s, order["order_id"])
    assert exc.code == "cancel_cutoff_passed"


# ------------------------------------------------------------------ scenario 18: invalid schedules
def test_invalid_schedules(db):
    s = new_session(db)
    parse = kitchen_service.parse_local_datetime
    assert error_of(order_service.schedule_delivery, db, s, parse("2027-01-26", "13:00")).code == "invalid_schedule"
    assert error_of(order_service.schedule_delivery, db, s, parse("2026-11-26", "12:00")).code == "invalid_schedule"
    assert error_of(order_service.schedule_delivery, db, s, parse("2026-11-27", "23:30")).code == "invalid_schedule"
    db.get(Branch, 1).closed_dates = ["2026-11-28"]
    db.commit()
    exc = error_of(order_service.schedule_delivery, db, s, parse("2026-11-28", "13:00"))
    assert exc.code == "invalid_schedule" and "29" in exc.details["next_open_date"]
    with pytest.raises(ValidationError):
        parse("next friday", "1 pm")
    with pytest.raises(ValidationError):
        parse("2026-12-01", "25:00")


def test_scheduled_later_today(db):
    s = new_session(db)
    order_service.schedule_delivery(db, s, kitchen_service.parse_local_datetime("today", "7:30 pm"))
    order = place(db, s)
    assert order["status"] == OrderStatus.SCHEDULED and "7:30 PM today" == order["estimated_delivery_time"]


def test_status_follows_kitchen_schedule(db, clock, monkeypatch):
    settings = dataclasses.replace(order_service.get_settings(), simulate_order_progress=True)
    monkeypatch.setattr(order_service, "get_settings", lambda: settings)
    s = new_session(db)
    oid = place(db, s)["order_id"]
    tracked = order_service.track_order(db, s, oid)["order"]
    assert tracked["status"] == OrderStatus.CONFIRMED and tracked["cancellable"]  # 2-minute accept/cancel window
    clock.advance(2)
    assert order_service.track_order(db, s, oid)["order"]["status"] == OrderStatus.PREPARING
    clock.advance(31)
    assert order_service.track_order(db, s, oid)["order"]["status"] == OrderStatus.OUT_FOR_DELIVERY
    clock.advance(70)
    assert order_service.track_order(db, s, oid)["order"]["status"] == OrderStatus.DELIVERED


# ------------------------------------------------------------------ infrastructure
def test_upgrade_schema_is_idempotent():
    assert upgrade_schema() == []
    assert upgrade_schema() == []


def test_branches_seeded(db):
    assert {b.city for b in db.scalars(select(Branch))} == {"Chennai", "Coimbatore", "Salem"}
