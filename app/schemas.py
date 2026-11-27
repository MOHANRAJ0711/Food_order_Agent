"""Request bodies for the REST API (responses are plain dicts from services)."""
from __future__ import annotations

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=8, max_length=64)
    message: str = Field(min_length=1, max_length=2000)
    language: str | None = Field(default=None, max_length=10, description="e.g. ta-IN; the reply language")


class AddCartItem(BaseModel):
    food_id: int | None = None
    food_name: str | None = Field(default=None, max_length=120)
    quantity: int = Field(default=1, ge=1)
    note: str | None = Field(default=None, max_length=150)


class UpdateCartItem(BaseModel):
    quantity: int = Field(ge=0)


class DeliveryDetails(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=25)
    address: str | None = Field(default=None, max_length=500)
    landmark: str | None = Field(default=None, max_length=255)
    instructions: str | None = Field(default=None, max_length=500)
    area: str | None = Field(default=None, max_length=200)
    house_no: str | None = Field(default=None, max_length=40)
    street: str | None = Field(default=None, max_length=160)
    pincode: str | None = Field(default=None, max_length=10)
    town: str | None = Field(default=None, max_length=120)
    village: str | None = Field(default=None, max_length=120)


class PlaceOrderRequest(BaseModel):
    confirmation_token: str = Field(min_length=4, max_length=64)


class CancelOrderRequest(BaseModel):
    confirm: bool = False


class TTSRequest(BaseModel):
    text: str = Field(min_length=1, max_length=3000)
    voice: str | None = Field(default=None, max_length=40)


class StatusUpdate(BaseModel):
    status: str


class AvailabilityUpdate(BaseModel):
    available: bool


class ScheduleRequest(BaseModel):
    date: str = Field(min_length=1, max_length=20, description="YYYY-MM-DD, 'today' or 'tomorrow'")
    time: str = Field(min_length=1, max_length=12, description="e.g. 13:00 or 1 pm")


class AreaCheck(BaseModel):
    area: str = Field(min_length=1, max_length=200)


class BranchUpdate(BaseModel):
    open_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    close_time: str | None = Field(default=None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    closed_dates: list[str] | None = None
    active: bool | None = None
    radius_km: float | None = Field(default=None, gt=0, le=200)


class CapacityUpdate(BaseModel):
    preparation_time: int | None = Field(default=None, ge=1, le=600)
    batch_size: int | None = Field(default=None, ge=1, le=10000)
    stations: int | None = Field(default=None, ge=1, le=100)
    daily_capacity: int | None = Field(default=None, ge=0, le=100000)
    advance_portions_per_day: int | None = Field(default=None, ge=1, le=100000)
    max_bulk_per_day: int | None = Field(default=None, ge=0, le=100000)


class NoteUpdate(BaseModel):
    note: str = Field(max_length=150)


class OrderTypeRequest(BaseModel):
    order_type: str = Field(min_length=1, max_length=20, description="delivery or takeaway")
    branch: str | None = Field(default=None, max_length=120)


class SupportRequestBody(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
    order_id: str | None = Field(default=None, max_length=40)


class LocalityUpdate(BaseModel):
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    pincode: str | None = Field(default=None, pattern=r"^([1-9][0-9]{5})?$", description="'' clears it")
    parent: str | None = Field(default=None, max_length=120, description="for a landmark: the area it stands in")
    verified: bool | None = None
