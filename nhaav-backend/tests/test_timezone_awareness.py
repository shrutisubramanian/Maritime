"""Regression tests for the PostgreSQL timezone defect (review finding A1).

Production stores the affected columns as `DateTime(timezone=True)` -> PostgreSQL
`timestamptz` -> the driver returns a timezone-AWARE datetime. SQLite (used by
every other test) ignores the timezone and returns a NAIVE one, so a
naive/aware mix only blows up in production:

    TypeError: can't compare offset-naive and offset-aware datetimes

These tests deliberately feed AWARE datetimes into the paths that do Python-side
comparison or arithmetic, and also assert the naive (local SQLite) behaviour is
unchanged.
"""
import hashlib
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401 - load every table for create_all
from app.database import Base
from app.models.access_token import AccessPack, AccessToken, AccessTokenStatus
from app.models.service import Service, ServiceListingStatus
from app.models.supply_listing import SupplyListing, SupplyListingStatus
from app.models.user import User, UserRole
from app.services.access_token_service import AccessTokenService
from app.services.listing_fee_service import ListingFeeService
from app.services.subscription_service import SubscriptionService
from app.utils.timezone import as_utc

# Module globals are rebound by the isolation fixture below.
engine = None
TestingSessionLocal = None

# Temporary database used by this module's isolation fixture.
TMP_DB_NAME = "test_timezone_awareness_test.db"
_TEMP_DB_PATH = None

# Fixed database this module must never open or modify.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_timezone_awareness.db",
)
LEGACY_DB_SHA256 = "4394F02DB14594AAD11191B19473C19ED31BD4058BE949B8FD46D3C9D3AEF183"
LEGACY_DB_SIZE = 843776


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    previous_engine = engine
    previous_session_local = TestingSessionLocal

    temp_engine = None
    try:
        db_path = tmp_path_factory.mktemp("timezone_awareness") / TMP_DB_NAME
        _TEMP_DB_PATH = Path(db_path).resolve()

        temp_engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        temp_session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=temp_engine
        )

        Base.metadata.create_all(bind=temp_engine)

        engine = temp_engine
        TestingSessionLocal = temp_session_local

        yield
    finally:
        try:
            engine = previous_engine
            TestingSessionLocal = previous_session_local
        finally:
            if temp_engine is not None:
                temp_engine.dispose()
            _TEMP_DB_PATH = None


@pytest.fixture()
def db():
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


def _aware(hours: float) -> datetime:
    """What psycopg2 hands back for a `timestamptz` column."""
    return datetime.now(timezone.utc) + timedelta(hours=hours)


# --------------------------------------------------------------- the helper
def test_as_utc_normalizes_naive_and_aware_values():
    naive = datetime(2026, 1, 1, 12, 0, 0)
    assert as_utc(naive) == datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    assert as_utc(naive).tzinfo is timezone.utc

    plus_five = datetime(2026, 1, 1, 17, 0, 0, tzinfo=timezone(timedelta(hours=5)))
    assert as_utc(plus_five) == datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


# ------------------------------------------- paid login: session payload math
def test_session_payload_accepts_timezone_aware_expiry():
    """`/auth/login` for a gated account must not raise on a timestamptz row."""
    token = AccessToken(
        id=uuid.uuid4(),
        pack_id=uuid.uuid4(),
        status=AccessTokenStatus.active,
        activated_at=_aware(-1),
        expires_at=_aware(6),
    )

    payload = AccessTokenService._session_payload(token, datetime.utcnow(), reused=False)

    assert 5 * 3600 < payload["remaining_seconds"] <= 6 * 3600
    assert payload["reused"] is False


def test_session_payload_still_accepts_naive_expiry():
    """The local SQLite shape (naive) keeps working exactly as before."""
    token = AccessToken(
        id=uuid.uuid4(),
        pack_id=uuid.uuid4(),
        status=AccessTokenStatus.active,
        activated_at=datetime.utcnow() - timedelta(hours=1),
        expires_at=datetime.utcnow() + timedelta(hours=6),
    )

    payload = AccessTokenService._session_payload(token, datetime.utcnow(), reused=True)

    assert 5 * 3600 < payload["remaining_seconds"] <= 6 * 3600
    assert payload["reused"] is True


def test_session_payload_clamps_a_closed_aware_window_to_zero():
    token = AccessToken(
        id=uuid.uuid4(),
        pack_id=uuid.uuid4(),
        status=AccessTokenStatus.active,
        expires_at=_aware(-2),
    )

    payload = AccessTokenService._session_payload(token, datetime.utcnow(), reused=False)

    assert payload["remaining_seconds"] == 0


# ------------------------------- paid access status: subscription overview math
def _gated_user_with_active_pass(db) -> tuple[User, AccessToken]:
    user = User(
        email=f"{uuid.uuid4().hex}@example.com",
        password_hash="x",
        role=UserRole.provider,
        full_name="Timezone Vendor",
        is_verified=True,
        access_control_enabled=True,
        created_at=datetime.utcnow(),
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    pack = AccessPack(owner_user_id=user.id, token_count=1)
    db.add(pack)
    db.commit()
    db.refresh(pack)

    token = AccessToken(
        owner_user_id=user.id,
        current_user_id=user.id,
        pack_id=pack.id,
        status=AccessTokenStatus.active,
        available_at=datetime.utcnow(),
        activated_at=datetime.utcnow(),
        expires_at=datetime.utcnow() + timedelta(hours=6),
    )
    db.add(token)
    db.commit()
    return user, token


def test_subscription_status_accepts_timezone_aware_active_pass(db):
    """Paid access status must survive a tz-aware `expires_at` from PostgreSQL."""
    user, token = _gated_user_with_active_pass(db)

    # Prove the identity-mapped instance carries the PostgreSQL shape.
    loaded = db.query(AccessToken).filter(AccessToken.id == token.id).one()
    loaded.expires_at = _aware(6)
    assert loaded.expires_at.tzinfo is not None

    status = SubscriptionService.get_subscription_status(db, user)

    assert status["active_pass"] is not None
    assert status["active_pass"]["remaining_seconds"] > 0


# --------------------------------------- provider/supplier listing visibility
def test_service_is_live_with_timezone_aware_window():
    live = Service(
        provider_id=uuid.uuid4(),
        status=ServiceListingStatus.approved,
        expires_at=_aware(24),
    )
    expired = Service(
        provider_id=uuid.uuid4(),
        status=ServiceListingStatus.approved,
        expires_at=_aware(-24),
    )

    assert live.is_live is True
    assert expired.is_live is False


def test_supply_listing_is_live_with_timezone_aware_window():
    live = SupplyListing(
        supplier_id=uuid.uuid4(),
        status=SupplyListingStatus.approved,
        expires_at=_aware(24),
    )
    expired = SupplyListing(
        supplier_id=uuid.uuid4(),
        status=SupplyListingStatus.approved,
        expires_at=_aware(-24),
    )

    assert live.is_live is True
    assert expired.is_live is False


def test_is_live_unchanged_for_naive_local_values():
    naive_live = Service(
        provider_id=uuid.uuid4(),
        status=ServiceListingStatus.approved,
        expires_at=datetime.utcnow() + timedelta(hours=1),
    )
    assert naive_live.is_live is True


def test_listing_fee_visibility_accepts_timezone_aware_window():
    live = Service(
        provider_id=uuid.uuid4(),
        status=ServiceListingStatus.approved,
        expires_at=_aware(24),
    )
    expired = SupplyListing(
        supplier_id=uuid.uuid4(),
        status=SupplyListingStatus.approved,
        expires_at=_aware(-24),
    )

    assert ListingFeeService.is_live(live) is True
    assert ListingFeeService.is_live(live, now=datetime.now(timezone.utc)) is True
    assert ListingFeeService.is_live(expired) is False


class TestDatabaseIsolation:
    """The module must run against a temporary database."""

    def test_engine_points_to_temporary_database(self):
        assert _TEMP_DB_PATH is not None
        active = Path(engine.url.database).resolve()
        assert active == _TEMP_DB_PATH
        assert active != Path(LEGACY_DB_PATH).resolve()

    def test_session_factory_is_bound_to_temp_engine(self):
        assert TestingSessionLocal.kw["bind"] is engine
        assert TestingSessionLocal.kw["autocommit"] is False
        assert TestingSessionLocal.kw["autoflush"] is False

    def test_legacy_fixed_database_is_unchanged(self):
        assert os.path.exists(LEGACY_DB_PATH), (
            f"Legacy DB is missing: {LEGACY_DB_PATH}"
        )
        assert os.path.getsize(LEGACY_DB_PATH) == LEGACY_DB_SIZE
        with open(LEGACY_DB_PATH, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest().upper()
        assert digest == LEGACY_DB_SHA256
        # No journal side files may appear beside the legacy database.
        assert not os.path.exists(LEGACY_DB_PATH + "-wal")
        assert not os.path.exists(LEGACY_DB_PATH + "-shm")
