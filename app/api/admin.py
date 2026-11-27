"""Restaurant-side operations (protected by X-Admin-Key)."""
import secrets
from datetime import date

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import Branch, Locality
from app.schemas import AvailabilityUpdate, BranchUpdate, CapacityUpdate, LocalityUpdate, StatusUpdate
from app.services import kitchen_service, menu_service, order_service, support_service
from app.services.errors import NotFoundError, ValidationError


def require_admin(x_admin_key: str | None = Header(default=None)) -> None:
    expected = get_settings().admin_api_key
    if not expected:
        raise HTTPException(status_code=503, detail="Admin API disabled: set ADMIN_API_KEY.")
    if not x_admin_key or not secrets.compare_digest(x_admin_key, expected):
        raise HTTPException(status_code=401, detail="Invalid admin key.")


router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_admin)])


def _branch(db: Session, branch_id: int) -> Branch:
    branch = db.get(Branch, branch_id)
    if branch is None:
        raise NotFoundError(f"No branch with id {branch_id}.", code="branch_not_found")
    return branch


def branch_dict(branch: Branch) -> dict:
    return {
        "branch_id": branch.branch_id, "name": branch.name, "city": branch.city, "address": branch.address,
        "lat": branch.lat, "lng": branch.lng, "radius_km": branch.radius_km, "open_time": branch.open_time,
        "close_time": branch.close_time, "closed_dates": branch.closed_dates or [], "active": branch.active,
    }


@router.patch("/orders/{order_id}/status")
def update_order_status(order_id: str, body: StatusUpdate, db: Session = Depends(get_db)):
    return order_service.update_status(db, order_id, body.status)


@router.patch("/menu/{food_id}/availability")
def update_availability(food_id: int, body: AvailabilityUpdate, db: Session = Depends(get_db)):
    return menu_service.set_availability(db, food_id, body.available)


@router.patch("/menu/{food_id}/capacity")
def update_capacity(food_id: int, body: CapacityUpdate, db: Session = Depends(get_db)):
    item = menu_service.get_item(db, food_id)
    for field, value in body.model_dump(exclude_none=True).items():
        setattr(item, field, value)
    db.commit()
    return menu_service.get_food_details(db, food_id)


@router.get("/branches")
def list_branches(db: Session = Depends(get_db)):
    return {"ok": True, "branches": [branch_dict(b) for b in db.scalars(select(Branch).order_by(Branch.branch_id))]}


@router.patch("/branches/{branch_id}")
def update_branch(branch_id: int, body: BranchUpdate, db: Session = Depends(get_db)):
    branch = _branch(db, branch_id)
    changes = body.model_dump(exclude_none=True)
    for d in changes.get("closed_dates", []):
        try:
            date.fromisoformat(d)
        except ValueError:
            raise ValidationError(f"closed_dates must be YYYY-MM-DD, got {d!r}.", code="invalid_date")
    open_t, close_t = changes.get("open_time", branch.open_time), changes.get("close_time", branch.close_time)
    if open_t >= close_t:
        raise ValidationError("close_time must be after open_time (hours past midnight are not supported).",
                              code="invalid_hours")
    for field, value in changes.items():
        setattr(branch, field, value)
    db.commit()
    return {"ok": True, "branch": branch_dict(branch), "status": kitchen_service.shop_status(branch)}


@router.get("/support-requests")
def support_requests(status: str | None = "open", db: Session = Depends(get_db)):
    return support_service.list_requests(db, status or None)


@router.get("/kitchen/{branch_id}")
def kitchen_load(branch_id: int, on: str | None = None, db: Session = Depends(get_db)):
    branch = _branch(db, branch_id)
    try:
        d = date.fromisoformat(on) if on else kitchen_service.to_local(kitchen_service.current_time()).date()
    except ValueError:
        raise ValidationError("Date must be YYYY-MM-DD.", code="invalid_date")
    return kitchen_service.kitchen_load(db, branch, d)


@router.get("/localities")
def list_localities(kind: str | None = None, db: Session = Depends(get_db)):
    """Areas, towns, villages and landmarks the agent knows (approx = coordinates still approximate)."""
    stmt = select(Locality).order_by(Locality.kind, Locality.name)
    if kind:
        stmt = stmt.where(Locality.kind == kind)
    return {"ok": True, "localities": [
        {"locality_id": loc.locality_id, "name": loc.name, "kind": loc.kind, "taluk": loc.taluk, "block": loc.block,
         "pincode": loc.pincode or None, "parent": loc.parent, "lat": loc.lat, "lng": loc.lng, "approx": loc.approx,
         "verified": loc.verified} for loc in db.scalars(stmt)]}


@router.patch("/localities/{locality_id}")
def update_locality(locality_id: int, body: LocalityUpdate, db: Session = Depends(get_db)):
    """Correct a town's coordinates / PIN or a landmark's area. Corrected coordinates are no longer approximate."""
    loc = db.get(Locality, locality_id)
    if loc is None:
        raise NotFoundError(f"No locality with id {locality_id}.", code="locality_not_found")
    changes = body.model_dump(exclude_none=True)
    if "lat" in changes or "lng" in changes:
        loc.approx = False
    for field, value in changes.items():
        setattr(loc, field, value)
    db.commit()
    return {"ok": True, "locality_id": loc.locality_id, "name": loc.name, "pincode": loc.pincode or None,
            "lat": loc.lat, "lng": loc.lng, "approx": loc.approx, "verified": loc.verified}
