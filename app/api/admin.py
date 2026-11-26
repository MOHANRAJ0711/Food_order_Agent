"""Restaurant-side operations (protected by X-Admin-Key)."""
import secrets

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.schemas import AvailabilityUpdate, StatusUpdate
from app.services import menu_service, order_service


def require_admin(x_admin_key: str | None = Header(default=None)) -> None:
    expected = get_settings().admin_api_key
    if not expected:
        raise HTTPException(status_code=503, detail="Admin API disabled: set ADMIN_API_KEY.")
    if not x_admin_key or not secrets.compare_digest(x_admin_key, expected):
        raise HTTPException(status_code=401, detail="Invalid admin key.")


router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_admin)])


@router.patch("/orders/{order_id}/status")
def update_order_status(order_id: str, body: StatusUpdate, db: Session = Depends(get_db)):
    return order_service.update_status(db, order_id, body.status)


@router.patch("/menu/{food_id}/availability")
def update_availability(food_id: int, body: AvailabilityUpdate, db: Session = Depends(get_db)):
    return menu_service.set_availability(db, food_id, body.available)
