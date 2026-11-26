"""Session-scoped REST endpoints: cart, bill, delivery details and orders.
These call exactly the same services the agent's tools use."""
import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import AgentSession
from app.schemas import AddCartItem, CancelOrderRequest, DeliveryDetails, PlaceOrderRequest, UpdateCartItem
from app.services import billing_service, cart_service, customer_service, order_service, session_service

router = APIRouter(prefix="/api/sessions", tags=["session"])


def current_session(session_id: str, db: Session = Depends(get_db)) -> AgentSession:
    session = session_service.get_or_create_session(db, session_id)
    db.commit()
    return session


@router.post("")
def create_session(db: Session = Depends(get_db)):
    session = session_service.get_or_create_session(db, uuid.uuid4().hex)
    db.commit()
    return {"ok": True, "session_id": session.session_id}


# ------------------------------------------------------------------ cart
@router.get("/{session_id}/cart")
def view_cart(session: AgentSession = Depends(current_session), db: Session = Depends(get_db)):
    return cart_service.view_cart(db, session)


@router.post("/{session_id}/cart/items")
def add_item(body: AddCartItem, session: AgentSession = Depends(current_session), db: Session = Depends(get_db)):
    return cart_service.add_to_cart(db, session, quantity=body.quantity, food_id=body.food_id, food_name=body.food_name)


@router.patch("/{session_id}/cart/items/{food_id}")
def update_item(food_id: int, body: UpdateCartItem, session: AgentSession = Depends(current_session),
                db: Session = Depends(get_db)):
    return cart_service.update_cart(db, session, quantity=body.quantity, food_id=food_id)


@router.delete("/{session_id}/cart/items/{food_id}")
def remove_item(food_id: int, session: AgentSession = Depends(current_session), db: Session = Depends(get_db)):
    return cart_service.remove_from_cart(db, session, food_id=food_id)


@router.delete("/{session_id}/cart")
def clear_cart(session: AgentSession = Depends(current_session), db: Session = Depends(get_db)):
    return cart_service.clear_cart(db, session)


# ------------------------------------------------------------------ bill
@router.get("/{session_id}/bill")
def bill(coupon_code: str | None = None, remove_coupon: bool = False,
         session: AgentSession = Depends(current_session), db: Session = Depends(get_db)):
    return billing_service.calculate_bill(db, session, coupon_code=coupon_code, remove_coupon=remove_coupon)


# ------------------------------------------------------------------ delivery
@router.get("/{session_id}/delivery")
def get_delivery(session: AgentSession = Depends(current_session)):
    return customer_service.get_delivery_details(session)


@router.put("/{session_id}/delivery")
def set_delivery(body: DeliveryDetails, session: AgentSession = Depends(current_session),
                 db: Session = Depends(get_db)):
    result = customer_service.set_delivery_details(db, session, **body.model_dump())
    if not result["ok"]:
        raise HTTPException(status_code=422, detail=result)
    return result


# ------------------------------------------------------------------ orders
@router.post("/{session_id}/orders/prepare")
def prepare_order(session: AgentSession = Depends(current_session), db: Session = Depends(get_db)):
    """Step 1: validate and get the final bill + a one-time confirmation token."""
    return order_service.prepare_order(db, session)


@router.post("/{session_id}/orders")
def place_order(session_id: str, body: PlaceOrderRequest, db: Session = Depends(get_db)):
    """Step 2: place the order with the token from /prepare (idempotent)."""
    return order_service.place_order(db, session_id, body.confirmation_token)


@router.get("/{session_id}/orders")
def order_history(session: AgentSession = Depends(current_session), db: Session = Depends(get_db)):
    return order_service.get_order_history(db, session)


@router.get("/{session_id}/orders/latest")
def latest_order(session: AgentSession = Depends(current_session), db: Session = Depends(get_db)):
    return order_service.track_order(db, session)


@router.get("/{session_id}/orders/{order_id}")
def track_order(order_id: str, phone: str | None = None, session: AgentSession = Depends(current_session),
                db: Session = Depends(get_db)):
    return order_service.track_order(db, session, order_id=order_id, phone=phone)


@router.post("/{session_id}/orders/{order_id}/cancel")
def cancel_order(order_id: str, body: CancelOrderRequest, session: AgentSession = Depends(current_session),
                 db: Session = Depends(get_db)):
    if not body.confirm:
        return order_service.prepare_cancellation(db, session, order_id)
    return order_service.cancel_order(db, session, order_id, skip_token=True)
