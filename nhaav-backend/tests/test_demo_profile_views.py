"""The demo profile-view metric is deterministic and writes one notification per
three-day interval through the existing notifications table.
"""
import hashlib
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401 - load every table for create_all
from app.database import Base
from app.models.notification import Notification
from app.models.user import User, UserRole
from app.services.profile_view_simulation_service import SimulatedProfileViewsService

# The database is a temporary file under pytest's tmp_path_factory. The engine
# and the session factory are bound to it inside _schema, so no engine exists
# at import time and the protected ./test_demo_profile_views.db file is never
# opened, changed or deleted.
TMP_DB_NAME = "test_demo_profile_views_test.db"
engine = None  # type: ignore[assignment]
TestingSessionLocal = None  # type: ignore[assignment]
_TEMP_DB_PATH = None

# The fixed database file this module must never create or modify. Its parent is
# the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_demo_profile_views.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check in TestDatabaseIsolation.
LEGACY_DB_SHA256 = "4DF59F56772A39248109CD842847E5787E43B7AD8885CB5CB08FB8643BFB952A"
LEGACY_DB_SIZE = 843776


@pytest.fixture(scope="module", autouse=True)
def _schema(tmp_path_factory):
    """Bind the module, and all its tests, to one temporary SQLite database.

    The module shares one database on purpose, so the schema and any stored rows
    stay visible across tests. Teardown disposes the temporary engine and clears
    the module globals, even when setup or a test fails.
    """
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    try:
        db_path = tmp_path_factory.mktemp("demo_profile_views") / TMP_DB_NAME
        _TEMP_DB_PATH = Path(db_path).resolve()
        assert str(_TEMP_DB_PATH) != os.path.abspath(LEGACY_DB_PATH), (
            "Fixture must not use the fixed legacy database path"
        )
        engine = create_engine(
            f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
        )
        TestingSessionLocal = sessionmaker(
            autocommit=False, autoflush=False, bind=engine
        )
        Base.metadata.create_all(bind=engine)

        yield
    finally:
        try:
            if engine is not None:
                engine.dispose()
        finally:
            engine = None
            TestingSessionLocal = None
            _TEMP_DB_PATH = None


@pytest.fixture()
def db():
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


def _make_user(db, role=UserRole.provider, days_old=0, email=None):
    user = User(
        email=email or f"{uuid.uuid4().hex}@example.com",
        password_hash="x",
        role=role,
        full_name="Demo Vendor",
        is_verified=True,
        created_at=datetime.utcnow() - timedelta(days=days_old),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def test_snapshot_is_stable_and_moves_every_three_days(db):
    user = _make_user(db, days_old=0)
    day_zero = SimulatedProfileViewsService.snapshot(user)
    assert day_zero["profile_views_is_demo"] is True
    assert 10 <= day_zero["profile_views"] <= 99
    assert SimulatedProfileViewsService.snapshot(user) == day_zero

    user.created_at = datetime.utcnow() - timedelta(days=3)
    db.commit()
    day_three = SimulatedProfileViewsService.snapshot(user)
    assert day_three["profile_views"] == day_zero["profile_views"] + 3

    user.created_at = datetime.utcnow() - timedelta(days=6)
    db.commit()
    day_six = SimulatedProfileViewsService.snapshot(user)
    assert day_six["profile_views"] == day_zero["profile_views"] + 6


def test_different_vendors_get_different_baselines(db):
    values = {
        SimulatedProfileViewsService.snapshot(_make_user(db))["profile_views"]
        for _ in range(8)
    }
    assert len(values) > 1


def test_clients_have_no_demo_metric_or_notification(db):
    client = _make_user(db, role=UserRole.client, days_old=30)
    assert SimulatedProfileViewsService.snapshot(client) is None
    assert SimulatedProfileViewsService.ensure_due_notification(db, client) is None
    assert db.query(Notification).filter(Notification.user_id == client.id).count() == 0


def test_notification_is_created_once_per_three_day_interval(db):
    user = _make_user(db, days_old=0)
    assert SimulatedProfileViewsService.ensure_due_notification(db, user) is None

    user.created_at = datetime.utcnow() - timedelta(days=3)
    db.commit()
    first = SimulatedProfileViewsService.ensure_due_notification(db, user)
    assert first is not None
    assert "received" in first.message.lower()
    assert "demo" in first.message.lower()

    again = SimulatedProfileViewsService.ensure_due_notification(db, user)
    assert again.id == first.id
    assert db.query(Notification).filter(Notification.user_id == user.id).count() == 1

    user.created_at = datetime.utcnow() - timedelta(days=6)
    db.commit()
    second = SimulatedProfileViewsService.ensure_due_notification(db, user)
    assert second is not None and second.id != first.id
    assert db.query(Notification).filter(Notification.user_id == user.id).count() == 2


def test_supplier_is_eligible(db):
    supplier = _make_user(db, role=UserRole.supplier, days_old=3)
    assert SimulatedProfileViewsService.snapshot(supplier)["profile_views"] >= 10
    assert SimulatedProfileViewsService.ensure_due_notification(db, supplier) is not None


# ---------------------------------------------------------------------------
# Database isolation
# ---------------------------------------------------------------------------

class TestDatabaseIsolation:
    """The module must run on a temporary database, never on the fixed file."""

    def test_engine_points_to_temporary_db_and_legacy_file_is_untouched(self):
        active_path = Path(engine.url.database).resolve()
        assert _TEMP_DB_PATH is not None, "_schema did not bind a temporary database"
        assert active_path == _TEMP_DB_PATH, f"Engine uses {active_path}"
        assert active_path.name == TMP_DB_NAME
        assert active_path.exists()
        assert active_path != Path(LEGACY_DB_PATH).resolve()

        # The module session factory must yield sessions on that engine.
        session = TestingSessionLocal()
        try:
            assert session.bind.url == engine.url
        finally:
            session.close()

        # The fixed file must still exist and match its recorded baseline.
        assert os.path.exists(LEGACY_DB_PATH), "Legacy DB file should still exist (untouched)"
        assert os.path.getsize(LEGACY_DB_PATH) == LEGACY_DB_SIZE, (
            f"Legacy DB size changed: {os.path.getsize(LEGACY_DB_PATH)} != {LEGACY_DB_SIZE}"
        )
        with open(LEGACY_DB_PATH, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest().upper()
        assert digest == LEGACY_DB_SHA256, (
            f"Legacy DB content changed: {digest} != {LEGACY_DB_SHA256}"
        )
