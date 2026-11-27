"""ORM models. Table layout follows the project spec, with a few additive columns
(session tracking, delivery snapshot on orders, search tags) needed for a
production-grade flow."""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class OrderStatus:
    PENDING = "Pending"
    SCHEDULED = "Scheduled"  # advance / bulk order for a future date
    CONFIRMED = "Confirmed"
    PREPARING = "Preparing"
    OUT_FOR_DELIVERY = "Out for Delivery"
    READY = "Ready"  # cooked and packed, waiting for the rider
    READY_FOR_PICKUP = "Ready for Pickup"  # takeaway orders
    REJECTED = "Rejected"  # restaurant could not accept the order (set by staff)
    PAYMENT_FAILED = "Payment Failed"  # payment at the door did not go through (set by staff)
    DELIVERED = "Delivered"  # for takeaway: collected
    CANCELLED = "Cancelled"

    ALL = [PENDING, SCHEDULED, CONFIRMED, PREPARING, READY, OUT_FOR_DELIVERY, READY_FOR_PICKUP, DELIVERED, CANCELLED,
           REJECTED, PAYMENT_FAILED]
    CANCELLABLE = {PENDING, SCHEDULED, CONFIRMED}
    ACTIVE = {PENDING, SCHEDULED, CONFIRMED, PREPARING, READY, OUT_FOR_DELIVERY, READY_FOR_PICKUP, PAYMENT_FAILED}
    NOT_COOKED = {CANCELLED, REJECTED}  # these orders hold no kitchen capacity


class Fulfilment:
    DELIVERY = "delivery"
    PICKUP = "pickup"  # takeaway from a branch


class Branch(Base):
    """A kitchen that cooks and delivers within `radius_km` of itself."""

    __tablename__ = "branches"

    branch_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    city: Mapped[str] = mapped_column(String(80))
    address: Mapped[str] = mapped_column(Text, default="")
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    radius_km: Mapped[float] = mapped_column(Float, default=50)
    open_time: Mapped[str] = mapped_column(String(5), default="10:00")   # "HH:MM", shop local time
    close_time: Mapped[str] = mapped_column(String(5), default="23:00")
    closed_dates: Mapped[list | None] = mapped_column(JSON, default=list)  # ["YYYY-MM-DD", ...] holidays
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Locality(Base):
    """A known delivery area (sample data). Matched by name / alias / pincode."""

    __tablename__ = "localities"

    locality_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    aliases: Mapped[str] = mapped_column(Text, default="")  # comma separated
    pincode: Mapped[str] = mapped_column(String(6), index=True)  # "" when unknown (never guessed)
    city: Mapped[str] = mapped_column(String(80))
    lat: Mapped[float] = mapped_column(Float)
    lng: Mapped[float] = mapped_column(Float)
    # Salem address data (see app/data/salem.py)
    kind: Mapped[str | None] = mapped_column(String(20))  # city_locality | town | village | landmark
    taluk: Mapped[str | None] = mapped_column(String(60))
    block: Mapped[str | None] = mapped_column(String(60))
    parent: Mapped[str | None] = mapped_column(String(120))  # landmark -> the locality/town it stands in
    approx: Mapped[bool | None] = mapped_column(Boolean, default=True)  # coordinates are approximate
    verified: Mapped[bool | None] = mapped_column(Boolean, default=True)  # data confirmed by the owner


class Customer(Base):
    __tablename__ = "customers"

    customer_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    address: Mapped[str | None] = mapped_column(Text)
    landmark: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    orders: Mapped[list[Order]] = relationship(back_populates="customer")


class Category(Base):
    __tablename__ = "categories"

    category_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    category_name: Mapped[str] = mapped_column(String(80), unique=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    items: Mapped[list[MenuItem]] = relationship(back_populates="category")


class MenuItem(Base):
    __tablename__ = "menu_items"

    food_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    food_name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.category_id"))
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    availability: Mapped[bool] = mapped_column(Boolean, default=True)
    preparation_time: Mapped[int] = mapped_column(Integer, default=15)  # minutes per batch
    food_type: Mapped[str] = mapped_column(String(10))  # "veg" | "non-veg"
    image_url: Mapped[str | None] = mapped_column(String(500))
    tags: Mapped[str] = mapped_column(Text, default="")  # search synonyms, comma separated
    # Kitchen capacity (per branch). See kitchen_service for how these are used.
    batch_size: Mapped[int | None] = mapped_column(Integer, default=10)  # portions per batch
    stations: Mapped[int | None] = mapped_column(Integer, default=1)  # batches cooked in parallel
    daily_capacity: Mapped[int | None] = mapped_column(Integer, default=200)  # normal same-day max
    advance_portions_per_day: Mapped[int | None] = mapped_column(Integer, default=80)  # extra per day of notice
    max_bulk_per_day: Mapped[int | None] = mapped_column(Integer, default=1000)  # ceiling on any date

    category: Mapped[Category] = relationship(back_populates="items")


class AgentSession(Base):
    """One conversation (browser tab). Holds delivery details collected so far,
    the pending confirmation (if any) and links to cart / customer."""

    __tablename__ = "sessions"

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.customer_id"))
    delivery_name: Mapped[str | None] = mapped_column(String(120))
    delivery_phone: Mapped[str | None] = mapped_column(String(20))
    delivery_address: Mapped[str | None] = mapped_column(Text)
    delivery_landmark: Mapped[str | None] = mapped_column(String(255))
    delivery_instructions: Mapped[str | None] = mapped_column(Text)
    coupon_code: Mapped[str | None] = mapped_column(String(40))
    turn_count: Mapped[int] = mapped_column(Integer, default=0)
    pending_action: Mapped[dict | None] = mapped_column(JSON)
    last_order_id: Mapped[str | None] = mapped_column(String(40))
    last_confirmation_token: Mapped[str | None] = mapped_column(String(64))
    # Delivery area routing + schedule (null scheduled_for = as soon as possible)
    delivery_area: Mapped[str | None] = mapped_column(String(120))
    locality_id: Mapped[int | None] = mapped_column(Integer)
    branch_id: Mapped[int | None] = mapped_column(Integer)
    distance_km: Mapped[float | None] = mapped_column(Float)
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_quote: Mapped[dict | None] = mapped_column(JSON)
    fulfilment: Mapped[str | None] = mapped_column(String(10))  # delivery (default) | pickup
    # Structured address (Salem): door/building no., street, PIN, village and nearest town
    house_no: Mapped[str | None] = mapped_column(String(40))
    street: Mapped[str | None] = mapped_column(String(160))
    pincode: Mapped[str | None] = mapped_column(String(6))
    pincode_verified: Mapped[bool | None] = mapped_column(Boolean)
    village: Mapped[str | None] = mapped_column(String(120))
    town: Mapped[str | None] = mapped_column(String(120))
    lookup_failures: Mapped[int | None] = mapped_column(Integer, default=0)  # order-lookup attempts that failed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    customer: Mapped[Customer | None] = relationship()


class Cart(Base):
    __tablename__ = "cart"

    cart_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.customer_id"))
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.session_id"), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    items: Mapped[list[CartItem]] = relationship(
        back_populates="cart", cascade="all, delete-orphan", order_by="CartItem.cart_item_id"
    )


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (UniqueConstraint("cart_id", "food_id", name="uq_cart_food"),)

    cart_item_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cart_id: Mapped[int] = mapped_column(ForeignKey("cart.cart_id", ondelete="CASCADE"))
    food_id: Mapped[int] = mapped_column(ForeignKey("menu_items.food_id"))
    quantity: Mapped[int] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(String(150))  # customisation, e.g. "less spicy, no onion"

    cart: Mapped[Cart] = relationship(back_populates="items")
    menu_item: Mapped[MenuItem] = relationship()


class Order(Base):
    __tablename__ = "orders"

    order_id: Mapped[str] = mapped_column(String(40), primary_key=True)  # backend generated
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.customer_id"), index=True)
    session_id: Mapped[str | None] = mapped_column(String(64), index=True)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    tax: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    delivery_charge: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    discount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    total_amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    coupon_code: Mapped[str | None] = mapped_column(String(40))
    order_status: Mapped[str] = mapped_column(String(30), default=OrderStatus.CONFIRMED)
    # Delivery snapshot (customer profile may change later)
    delivery_name: Mapped[str] = mapped_column(String(120))
    delivery_phone: Mapped[str] = mapped_column(String(20))
    delivery_address: Mapped[str] = mapped_column(Text)
    delivery_landmark: Mapped[str | None] = mapped_column(String(255))
    delivery_instructions: Mapped[str | None] = mapped_column(Text)
    estimated_delivery_minutes: Mapped[int] = mapped_column(Integer, default=45)
    # Routing + kitchen schedule snapshot
    branch_id: Mapped[int | None] = mapped_column(Integer, index=True)
    locality_id: Mapped[int | None] = mapped_column(Integer)
    delivery_area: Mapped[str | None] = mapped_column(String(120))
    distance_km: Mapped[float | None] = mapped_column(Float)
    order_type: Mapped[str | None] = mapped_column(String(12), default="asap")  # asap | scheduled
    fulfilment: Mapped[str | None] = mapped_column(String(10), default="delivery")  # delivery | pickup
    pincode: Mapped[str | None] = mapped_column(String(6))
    pincode_verified: Mapped[bool | None] = mapped_column(Boolean)
    village: Mapped[str | None] = mapped_column(String(120))
    town: Mapped[str | None] = mapped_column(String(120))
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kitchen_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kitchen_ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    estimated_delivery_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    timing_breakdown: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    customer: Mapped[Customer] = relationship(back_populates="orders")
    items: Mapped[list[OrderItem]] = relationship(
        back_populates="order", cascade="all, delete-orphan", order_by="OrderItem.order_item_id"
    )
    bookings: Mapped[list[ProductionBooking]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    order_item_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.order_id", ondelete="CASCADE"), index=True)
    food_id: Mapped[int] = mapped_column(ForeignKey("menu_items.food_id"))
    food_name: Mapped[str] = mapped_column(String(120))  # snapshot
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    total_price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    note: Mapped[str | None] = mapped_column(String(150))  # customisation for the kitchen

    order: Mapped[Order] = relationship(back_populates="items")


class ProductionBooking(Base):
    """Kitchen capacity ledger: one row per (order, dish). A booking occupies the
    dish's stations at its branch during [start_at, ready_at). Rows of cancelled
    orders are ignored by every capacity query, which frees the capacity."""

    __tablename__ = "production_bookings"
    __table_args__ = (Index("ix_booking_branch_food_date", "branch_id", "food_id", "production_date"),)

    booking_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.order_id", ondelete="CASCADE"), index=True)
    branch_id: Mapped[int] = mapped_column(Integer)
    food_id: Mapped[int] = mapped_column(ForeignKey("menu_items.food_id"))
    quantity: Mapped[int] = mapped_column(Integer)
    production_date: Mapped[date] = mapped_column(Date)  # shop-local date
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ready_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    is_bulk: Mapped[bool] = mapped_column(Boolean, default=False)

    order: Mapped[Order] = relationship(back_populates="bookings")


class SupportRequest(Base):
    """A customer asked for a human (complaint, angry caller, something the agent can't do)."""

    __tablename__ = "support_requests"

    request_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    phone: Mapped[str | None] = mapped_column(String(20))
    order_id: Mapped[str | None] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
