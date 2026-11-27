from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Branch
from app.services import billing_service, kitchen_service, location_service, menu_service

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


@router.get("/menu/recommendations")
def recommendations(food_type: str | None = None, category: str | None = None, db: Session = Depends(get_db)):
    return menu_service.recommendations(db, food_type=food_type, category=category)


@router.get("/menu/{food_id}")
def get_food_details(food_id: int, db: Session = Depends(get_db)):
    return menu_service.get_food_details(db, food_id)


@router.get("/menu/{food_id}/availability")
def check_availability(food_id: int, db: Session = Depends(get_db)):
    return menu_service.check_availability(db, food_id)


@router.get("/coupons")
def coupons():
    return {"ok": True, "coupons": billing_service.list_coupons()}


@router.get("/branches")
def branches(db: Session = Depends(get_db)):
    """Kitchens with their hours and whether they're open right now."""
    rows = db.scalars(select(Branch).where(Branch.active.is_(True)).order_by(Branch.branch_id))
    statuses = [{**kitchen_service.shop_status(b), "address": b.address, "radius_km": b.radius_km} for b in rows]
    return {"ok": True, "branches": statuses, "any_open": any(s["open_now"] for s in statuses)}


@router.get("/areas")
def areas(city: str | None = Query(default=None, max_length=80), db: Session = Depends(get_db)):
    return location_service.list_areas(db, city)


@router.get("/areas/check")
def check_area(q: str = Query(..., min_length=1, max_length=200), db: Session = Depends(get_db)):
    """Is this area / pincode deliverable, and from which kitchen?"""
    return {"ok": True, "deliverable": True, **location_service.resolve_and_route(db, q).to_dict()}
