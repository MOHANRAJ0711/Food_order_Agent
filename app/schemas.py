"""Request bodies for the REST API (responses are plain dicts from services)."""
from __future__ import annotations

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=8, max_length=64)
    message: str = Field(min_length=1, max_length=2000)


class AddCartItem(BaseModel):
    food_id: int | None = None
    food_name: str | None = Field(default=None, max_length=120)
    quantity: int = Field(default=1, ge=1)


class UpdateCartItem(BaseModel):
    quantity: int = Field(ge=0)


class DeliveryDetails(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=25)
    address: str | None = Field(default=None, max_length=500)
    landmark: str | None = Field(default=None, max_length=255)
    instructions: str | None = Field(default=None, max_length=500)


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
