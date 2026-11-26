from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.services import billing_service, menu_service

router = APIRouter(prefix="/api", tags=["menu"])


@router.get("/menu")
def get_menu(include_unavailable: bool = False, db: Session = Depends(get_db)):
    return menu_service.get_menu(db, include_unavailable=include_unavailable)


@router.get("/menu/search")
def search_menu(
    q: str = Query(..., min_length=1, max_length=200),
    food_type: str | None = None,
    max_price: float | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
):
    return menu_service.search_menu(db, q, food_type=food_type, max_price=max_price)


@router.get("/menu/{food_id}")
def get_food_details(food_id: int, db: Session = Depends(get_db)):
    return menu_service.get_food_details(db, food_id)


@router.get("/menu/{food_id}/availability")
def check_availability(food_id: int, db: Session = Depends(get_db)):
    return menu_service.check_availability(db, food_id)


@router.get("/coupons")
def coupons():
    return {"ok": True, "coupons": billing_service.list_coupons()}
