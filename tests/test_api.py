"""End-to-end REST flow: menu -> cart -> bill -> delivery -> order -> track -> cancel."""


def _id(client, name):
    return client.get("/api/menu/search", params={"q": name}).json()["results"][0]["food_id"]


DELIVERY = {"name": "Ravi Kumar", "phone": "9876543210", "address": "42 Usman Road, T. Nagar, Chennai",
            "landmark": "Opposite Metro station"}


def test_health_and_menu(client):
    assert client.get("/api/health").json()["ok"]
    menu = client.get("/api/menu").json()
    assert menu["item_count"] > 20
    assert client.get("/api/menu/99999").status_code == 404


def test_full_order_flow(client, sid):
    biryani, coke = _id(client, "chicken biryani"), _id(client, "coke")
    assert client.post(f"/api/sessions/{sid}/cart/items", json={"food_id": biryani, "quantity": 2}).status_code == 200
    assert client.post(f"/api/sessions/{sid}/cart/items", json={"food_id": coke, "quantity": 1}).status_code == 200
    r = client.patch(f"/api/sessions/{sid}/cart/items/{biryani}", json={"quantity": 3})
    assert r.json()["new_quantity"] == 3

    bill = client.get(f"/api/sessions/{sid}/bill").json()
    assert bill["subtotal"] == 900 and bill["delivery_charge"] == 0 and bill["total_amount"] == 945

    # Cannot prepare without delivery details
    r = client.post(f"/api/sessions/{sid}/orders/prepare")
    assert r.status_code == 422 and r.json()["error"] == "delivery_details_missing"

    assert client.put(f"/api/sessions/{sid}/delivery", json=DELIVERY).json()["complete"]
    staged = client.post(f"/api/sessions/{sid}/orders/prepare").json()
    token = staged["confirmation_token"]

    # Wrong token rejected
    assert client.post(f"/api/sessions/{sid}/orders", json={"confirmation_token": "nope1234"}).status_code == 409

    placed = client.post(f"/api/sessions/{sid}/orders", json={"confirmation_token": token}).json()
    order = placed["order"]
    assert order["order_id"].startswith("ORD-") and order["total_amount"] == 945
    assert order["status"] == "Confirmed"

    # Duplicate submission returns the same order, not a new one
    dup = client.post(f"/api/sessions/{sid}/orders", json={"confirmation_token": token}).json()
    assert dup["duplicate_submission"] and dup["order"]["order_id"] == order["order_id"]
    assert client.get(f"/api/sessions/{sid}/cart").json()["is_empty"]

    tracked = client.get(f"/api/sessions/{sid}/orders/latest").json()
    assert tracked["order"]["order_id"] == order["order_id"]
    assert client.get(f"/api/sessions/{sid}/orders").json()["count"] == 1

    # Another session can't see it without the phone number
    other = "x" * 32
    assert client.get(f"/api/sessions/{other}/orders/{order['order_id']}").status_code == 404
    assert client.get(f"/api/sessions/{other}/orders/{order['order_id']}",
                      params={"phone": "+919876543210"}).status_code == 200

    # Cancel: needs confirm, then works; then cannot cancel again into another state
    r = client.post(f"/api/sessions/{sid}/orders/{order['order_id']}/cancel", json={"confirm": False}).json()
    assert r["status"] == "awaiting_confirmation"
    r = client.post(f"/api/sessions/{sid}/orders/{order['order_id']}/cancel", json={"confirm": True}).json()
    assert r["order"]["status"] == "Cancelled"


def test_cart_change_invalidates_confirmation(client, sid):
    client.post(f"/api/sessions/{sid}/cart/items", json={"food_name": "Mutton Biryani", "quantity": 1})
    client.put(f"/api/sessions/{sid}/delivery", json=DELIVERY)
    token = client.post(f"/api/sessions/{sid}/orders/prepare").json()["confirmation_token"]
    client.post(f"/api/sessions/{sid}/cart/items", json={"food_name": "Sprite", "quantity": 1})
    r = client.post(f"/api/sessions/{sid}/orders", json={"confirmation_token": token})
    assert r.status_code == 409 and r.json()["error"] == "order_changed"


def test_unavailable_at_order_time(client, sid):
    item = _id(client, "paneer tikka")
    client.post(f"/api/sessions/{sid}/cart/items", json={"food_id": item, "quantity": 1})
    client.put(f"/api/sessions/{sid}/delivery", json=DELIVERY)
    headers = {"X-Admin-Key": "test-admin"}
    assert client.patch(f"/api/admin/menu/{item}/availability", json={"available": False}, headers=headers).status_code == 200
    r = client.post(f"/api/sessions/{sid}/orders/prepare")
    assert r.status_code == 422 and r.json()["error"] == "items_unavailable"


def test_admin_requires_key_and_status_rules(client, sid):
    client.post(f"/api/sessions/{sid}/cart/items", json={"food_name": "Veg Biryani", "quantity": 1})
    client.put(f"/api/sessions/{sid}/delivery", json=DELIVERY)
    token = client.post(f"/api/sessions/{sid}/orders/prepare").json()["confirmation_token"]
    oid = client.post(f"/api/sessions/{sid}/orders", json={"confirmation_token": token}).json()["order"]["order_id"]

    assert client.patch(f"/api/admin/orders/{oid}/status", json={"status": "Preparing"}).status_code == 401
    r = client.patch(f"/api/admin/orders/{oid}/status", json={"status": "out for delivery"},
                     headers={"X-Admin-Key": "test-admin"})
    assert r.json()["order"]["status"] == "Out for Delivery"
    r = client.post(f"/api/sessions/{sid}/orders/{oid}/cancel", json={"confirm": True})
    assert r.status_code == 409 and r.json()["error"] == "not_cancellable"


def test_chat_without_api_key_returns_503(client, sid):
    r = client.post("/api/chat", json={"session_id": sid, "message": "hi"})
    assert r.status_code == 503 and r.json()["error"] == "llm_unavailable"


def test_invalid_session_id(client):
    assert client.get("/api/sessions/bad!/cart").status_code == 422


ADMIN = {"X-Admin-Key": "test-admin"}


def test_branches_and_areas(client):
    b = client.get("/api/branches").json()
    assert b["any_open"] and {x["city"] for x in b["branches"]} == {"Chennai", "Coimbatore", "Salem"}
    areas = client.get("/api/areas", params={"city": "salem"}).json()
    assert any(a["area"] == "Attur" and not a["deliverable"] for a in areas["areas"])
    assert client.get("/api/areas/check", params={"q": "Tambaram"}).json()["branch_city"] == "Chennai"
    r = client.get("/api/areas/check", params={"q": "Ooty"})
    assert r.status_code == 422 and r.json()["error"] == "out_of_service_area"


def test_eta_schedule_and_kitchen_admin(client, sid):
    client.post(f"/api/sessions/{sid}/cart/items", json={"food_name": "Chicken Biryani", "quantity": 1000})
    client.put(f"/api/sessions/{sid}/delivery", json=DELIVERY)
    r = client.get(f"/api/sessions/{sid}/eta")
    assert r.status_code == 422 and r.json()["error"] == "needs_advance_booking"
    r = client.put(f"/api/sessions/{sid}/schedule", json={"date": r.json()["earliest_date"], "time": "19:00"})
    assert r.status_code == 200 and r.json()["timing"]["is_bulk"]
    token = client.post(f"/api/sessions/{sid}/orders/prepare").json()["confirmation_token"]
    order = client.post(f"/api/sessions/{sid}/orders", json={"confirmation_token": token}).json()["order"]
    assert order["status"] == "Scheduled"

    assert client.get("/api/admin/kitchen/1").status_code == 401
    load = client.get("/api/admin/kitchen/1", params={"on": "2026-12-06"}, headers=ADMIN).json()
    assert load["dishes"][0]["booked"] == 1000 and load["dishes"][0]["bulk_booked"] == 1000
    assert client.get("/api/admin/kitchen/1", params={"on": "06-12-2026"}, headers=ADMIN).status_code == 422


def test_admin_branch_and_capacity_updates(client):
    r = client.patch("/api/admin/branches/1", json={"closed_dates": ["2026-11-26"]}, headers=ADMIN)
    assert r.json()["status"]["reason"] == "holiday"
    assert client.patch("/api/admin/branches/1", json={"open_time": "23:30"}, headers=ADMIN).status_code == 422
    assert client.patch("/api/admin/branches/1", json={"close_time": "25:00"}, headers=ADMIN).status_code == 422
    assert client.patch("/api/admin/branches/1", json={"closed_dates": ["tomorrow"]}, headers=ADMIN).status_code == 422
    assert client.patch("/api/admin/branches/99", json={"active": False}, headers=ADMIN).status_code == 404
    biryani = _id(client, "chicken biryani")
    r = client.patch(f"/api/admin/menu/{biryani}/capacity", json={"daily_capacity": 50}, headers=ADMIN)
    assert r.json()["item"]["kitchen"]["daily_capacity"] == 50
    assert client.patch(f"/api/admin/menu/{biryani}/capacity", json={"stations": 0}, headers=ADMIN).status_code == 422
