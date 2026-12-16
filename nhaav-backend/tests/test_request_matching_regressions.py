"""Regression tests for the two request-matching launch blockers.

1. A supplier whose listing declares "Mumbai Port" must receive a procurement
   request submitted for "Mumbai" — the marketplace sends the canonical short
   port name while legacy listings store the fuller spelling.
2. A provider whose profile Main Category is "Ship Repair & Services" and whose
   head office is Mumbai must receive a service request for that category even
   when it has NO legacy `Service` row for it.
"""
import hashlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import Base, get_db
from app.models.user import User, UserRole
from app.models.profile import Profile, VerificationStatus
from app.models.service import Service
from app.models.supply_listing import SupplyListing, SupplyListingStatus
from app.models.vendor_category import VendorCategory, VendorType
from app.models.notification import Notification
from app.services.matching_service import MatchingService
from app.services.request_service import ServiceRequestService
from app.schemas.request import ServiceRequestCreate

engine = None
TestingSessionLocal = None

# Temporary database used by this module's isolation fixture.
TMP_DB_NAME = "test_request_matching_regressions_test.db"
_TEMP_DB_PATH = None

# Fixed database this module must never open or modify.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_request_matching_regression.db",
)
LEGACY_DB_SHA256 = "B1BC45C4029C19774DEFD76DC742415AB7F9F3EB8FFE284DF2387C051D1C1609"
LEGACY_DB_SIZE = 851968


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    _MISSING = object()
    previous_engine = engine
    previous_session_local = TestingSessionLocal
    previous_override = app.dependency_overrides.get(get_db, _MISSING)

    temp_engine = None
    try:
        db_path = tmp_path_factory.mktemp("request_matching_regressions") / TMP_DB_NAME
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
        app.dependency_overrides[get_db] = override_get_db

        yield
    finally:
        try:
            if previous_override is _MISSING:
                if get_db in app.dependency_overrides:
                    del app.dependency_overrides[get_db]
            else:
                app.dependency_overrides[get_db] = previous_override
        finally:
            try:
                engine = previous_engine
                TestingSessionLocal = previous_session_local
            finally:
                if temp_engine is not None:
                    temp_engine.dispose()
                _TEMP_DB_PATH = None


def _client(db, email="regression_client@nhaav.com"):
    user = User(
        email=email,
        password_hash="hashed_pw",
        role=UserRole.client,
        full_name="Regression Client",
        is_verified=True,
    )
    db.add(user)
    db.commit()
    db.add(
        Profile(
            user_id=user.id,
            company_name="Regression Shipping",
            verification_status=VerificationStatus.verified,
        )
    )
    db.commit()
    return user


def test_supplier_with_full_port_name_receives_request_for_short_port_name():
    db = TestingSessionLocal()
    try:
        client_user = _client(db, "port_client@nhaav.com")

        supplier = User(
            email="port_supplier@nhaav.com",
            password_hash="hashed",
            role=UserRole.supplier,
            full_name="Port Supplier",
            is_verified=True,
        )
        db.add(supplier)
        db.commit()
        db.add(
            Profile(
                user_id=supplier.id,
                company_name="Mumbai Spares",
                verification_status=VerificationStatus.verified,
                head_office="Mumbai",
            )
        )
        db.add(
            SupplyListing(
                supplier_id=supplier.id,
                name="Marine Lubricant Oil 20L Drum",
                category="Lubricants",
                status=SupplyListingStatus.approved,
                # The legacy/full spelling, exactly as the failing check found it.
                ports=["Port of Rotterdam", "Mumbai Port"],
            )
        )
        db.commit()

        created = ServiceRequestService.create_request(
            db,
            client_user.id,
            ServiceRequestCreate(
                title="Lubricants for dry dock",
                service_type="Lubricants",
                port="Mumbai",  # canonical short name the marketplace sends
                request_type="supply",
                quantity=2,
            ),
        )

        recipients = MatchingService.get_eligible_recipients(db, created)
        assert supplier.id in recipients, "supplier listing Mumbai Port must match a Mumbai request"

        notifs = db.query(Notification).filter(Notification.user_id == supplier.id).all()
        assert len(notifs) == 1
        assert notifs[0].title == "New Procurement Request"

        # No false positives: an unrelated port must not match.
        other = ServiceRequestService.create_request(
            db,
            client_user.id,
            ServiceRequestCreate(
                title="Lubricants for dry dock",
                service_type="Lubricants",
                port="Chennai",
                request_type="supply",
                quantity=2,
            ),
        )
        assert supplier.id not in MatchingService.get_eligible_recipients(db, other)
    finally:
        db.close()


def test_provider_matched_by_main_category_without_legacy_service_row():
    db = TestingSessionLocal()
    try:
        client_user = _client(db, "category_client@nhaav.com")

        category = VendorCategory(
            vendor_type=VendorType.provider, name="Ship Repair & Services"
        )
        db.add(category)
        db.commit()

        provider = User(
            email="category_provider@nhaav.com",
            password_hash="hashed",
            role=UserRole.provider,
            full_name="Category Provider",
            is_verified=True,
        )
        db.add(provider)
        db.commit()
        db.add(
            Profile(
                user_id=provider.id,
                company_name="Category Marine Works",
                verification_status=VerificationStatus.verified,
                primary_category_id=category.id,
                head_office="Mumbai",
                ports_served=["Mumbai"],
            )
        )
        db.commit()

        # Deliberately NO Service row for "Ship Repair & Services".
        created = ServiceRequestService.create_request(
            db,
            client_user.id,
            ServiceRequestCreate(
                title="Main category service request",
                service_type="Ship Repair & Services",
                port="Mumbai",
                request_type="service",
            ),
        )

        recipients = MatchingService.get_eligible_recipients(db, created)
        assert provider.id in recipients, (
            "a verified provider whose Main Category matches the request must be eligible"
        )

        notifs = db.query(Notification).filter(Notification.user_id == provider.id).all()
        assert len(notifs) == 1
        assert notifs[0].title == "New Procurement Request"

        # A different category must not reach this provider.
        other = ServiceRequestService.create_request(
            db,
            client_user.id,
            ServiceRequestCreate(
                title="Different category",
                service_type="Fuel and Bunkering",
                port="Mumbai",
                request_type="service",
            ),
        )
        assert provider.id not in MatchingService.get_eligible_recipients(db, other)
    finally:
        db.close()


class TestDatabaseIsolation:
    """The request matching regressions must use the temporary database."""

    def test_engine_points_to_temporary_db_and_legacy_file_is_untouched(self):
        active_engine = engine
        active_path = Path(active_engine.url.database).resolve()

        assert _TEMP_DB_PATH is not None, "setup_db did not bind a temporary database"
        assert active_path == _TEMP_DB_PATH, f"Engine uses {active_path}"
        assert active_path.name == TMP_DB_NAME

        with active_engine.connect() as connection:
            assert connection.execute(text("SELECT 1")).scalar() == 1

        assert active_path.exists()
        assert active_path != Path(LEGACY_DB_PATH).resolve()

        session = TestingSessionLocal()
        try:
            assert session.bind is active_engine
        finally:
            session.close()

        assert app.dependency_overrides.get(get_db) is override_get_db

        assert os.path.exists(LEGACY_DB_PATH), "Legacy DB file should still exist (untouched)"
        assert os.path.getsize(LEGACY_DB_PATH) == LEGACY_DB_SIZE, (
            f"Legacy DB size changed: {os.path.getsize(LEGACY_DB_PATH)} != {LEGACY_DB_SIZE}"
        )
        with open(LEGACY_DB_PATH, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest().upper()
        assert digest == LEGACY_DB_SHA256, (
            f"Legacy DB content changed: {digest} != {LEGACY_DB_SHA256}"
        )
