import os
import tempfile
import uuid

# Configure before the app is imported.
_DB_FILE = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["DATABASE_URL"] = os.getenv("TEST_DATABASE_URL") or f"sqlite:///{_DB_FILE}"
os.environ["GEMINI_API_KEY"] = ""
os.environ["ADMIN_API_KEY"] = "test-admin"
os.environ["SIMULATE_ORDER_PROGRESS"] = "false"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.seed import seed_menu  # noqa: E402
from app.services import session_service  # noqa: E402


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
