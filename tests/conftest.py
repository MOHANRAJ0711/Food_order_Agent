import os
import tempfile
import uuid

# Configure before the app is imported.
_DB_FILE = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL") or f"sqlite:///{_DB_FILE}"
os.environ["GEMINI_API_KEY"] = ""
# Never call a real AI provider from tests, whatever keys a developer's .env holds.
os.environ["LLM_PROVIDER"] = "gemini"
os.environ["SEED_PROFILE"] = "demo_multi_city"  # existing tests use the 3-kitchen sample data; Salem has its own
os.environ["GROQ_API_KEY"] = ""
os.environ["LLM_API_KEY"] = ""
os.environ["ADMIN_API_KEY"] = "test-admin"
os.environ["SIMULATE_ORDER_PROGRESS"] = "false"
# Pin business rules so a developer's local .env can't change test outcomes.
for _key, _value in {"MAX_QUANTITY_PER_ITEM": "3000", "BRANCH_OPEN": "10:00", "BRANCH_CLOSE": "23:00",
                     "DELIVERY_RADIUS_KM": "50", "SHOP_TIMEZONE": "Asia/Kolkata", "PACKING_MINUTES": "5",
                     "AVG_DELIVERY_SPEED_KMPH": "25", "ROAD_FACTOR": "1.3", "MIN_TRAVEL_MINUTES": "10",
                     "ALLOW_PREBOOK_WHEN_CLOSED": "false", "BULK_CANCEL_CUTOFF_HOURS": "24",
                     "MAX_ADVANCE_DAYS": "60", "SCHEDULE_RECHECK_TOLERANCE_MIN": "10"}.items():
    os.environ[_key] = _value

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed_menu  # noqa: E402
from app.services import session_service  # noqa: E402


class Clock:
    """Frozen, settable clock in shop-local (IST) terms. Default: Thu 26 Nov 2026, 1:00 PM IST."""

    def __init__(self):
        self.now = self.local(2026, 11, 26, 13, 0)

    @staticmethod
    def local(y, mo, d, h, mi=0):
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo

        return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo("Asia/Kolkata")).astimezone(timezone.utc)

    def set(self, y, mo, d, h, mi=0):
        self.now = self.local(y, mo, d, h, mi)

    def at(self, h, mi=0):  # same day, another time
        from app.services import kitchen_service

        d = kitchen_service.to_local(self.now).date()
        self.set(d.year, d.month, d.day, h, mi)

    def advance(self, minutes):
        from datetime import timedelta

        self.now += timedelta(minutes=minutes)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    from app.services import kitchen_service

    c = Clock()
    monkeypatch.setattr(kitchen_service, "current_time", lambda: c.now)
    return c


@pytest.fixture(autouse=True)
def fresh_db():
    from app import models  # noqa: F401

    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_menu(db)
    yield


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


@pytest.fixture
def session(db):
    s = session_service.get_or_create_session(db, uuid.uuid4().hex)
    db.commit()
    return s


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def sid():
    return uuid.uuid4().hex


def food_id(db, name):
    from sqlalchemy import select

    from app.models import MenuItem

    return db.scalar(select(MenuItem.food_id).where(MenuItem.food_name == name))
