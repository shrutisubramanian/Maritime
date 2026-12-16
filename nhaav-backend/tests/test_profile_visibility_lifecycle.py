"""
Lifecycle rules for paid COMPANY-PROFILE visibility.

These close the gaps left by the main marketplace suite: the paid window a
verification actually grants, renewal extending instead of stacking, a rejected
payment granting nothing, expired entitlement disappearing from discovery, and a
receipt that is no longer on disk reporting a clean 404 rather than an error.

Nothing here touches the legacy listing-fee workflow: a listing fee buys showcase
time for ONE listing, a visibility payment buys the WHOLE company profile.
"""
import hashlib
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
import jwt
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.profile import Profile, VerificationStatus
from app.models.profile_visibility import (
    ProfileVisibility,
    ProfileVisibilityPlan,
    ProfileVisibilityStatus,
)
from app.models.service import Service, ServiceListingStatus
from app.models.supply_listing import SupplyListing, SupplyListingStatus
from app.models.user import User, UserRole
from app.services.profile_visibility_service import ProfileVisibilityService
from entitlement_helpers import grant_marketplace_access

engine = None
TestingSessionLocal = None

# Temporary database used by this module's isolation fixture.
TMP_DB_NAME = "test_profile_visibility_lifecycle_test.db"
_TEMP_DB_PATH = None

# Fixed database this module must never open or modify.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_profile_visibility_lifecycle.db",
)
LEGACY_DB_SHA256 = "7CD66C79DFDD795CEF002C3B08396F3E5E2F0147650970572CFEFBFFD2479E97"
LEGACY_DB_SIZE = 843776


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
        db_path = tmp_path_factory.mktemp("profile_visibility_lifecycle") / TMP_DB_NAME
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


@pytest.fixture(autouse=True)
def _pin_app_db():
    _MISSING = object()
    prev = app.dependency_overrides.get(get_db, _MISSING)
    app.dependency_overrides[get_db] = override_get_db
    yield
    if prev is _MISSING:
        if get_db in app.dependency_overrides:
            del app.dependency_overrides[get_db]
    else:
        app.dependency_overrides[get_db] = prev


@pytest.fixture(scope="module")
def api():
    return TestClient(app)


def _token(user: User) -> dict:
    tok = jwt.encode({"sub": str(user.id)}, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    return {"Authorization": f"Bearer {tok}"}


def _user(db, role, company, verified=True, email_prefix="u"):
    user = User(
        email=f"{uuid.uuid4().hex[:8]}_{email_prefix}@nhaav.test",
        password_hash="x",
        role=role,
        full_name=company,
        phone="+91 90000 00000",
        is_verified=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    db.add(
        Profile(
            user_id=user.id,
            company_name=company,
            verification_status=(
                VerificationStatus.verified if verified else VerificationStatus.pending
            ),
        )
    )
    db.commit()
    return user


def _buyer(db):
    buyer = _user(db, UserRole.client, "Buyer Co", verified=True, email_prefix="client")
    grant_marketplace_access(db, buyer)
    return buyer


def _profile_of(db, user: User) -> Profile:
    return db.query(Profile).filter(Profile.user_id == user.id).first()


def _payment(db, profile, plan="monthly", status=ProfileVisibilityStatus.SUBMITTED, receipt_path=None):
    days = 365 if plan == "annual" else 30
    base = 1_000_000 if plan == "annual" else 100_000
    gst = round(base * settings.GST_RATE_PERCENT / 100)
    payment = ProfileVisibility(
        profile_id=profile.id,
        owner_user_id=profile.user_id,
        plan=ProfileVisibilityPlan(plan),
        period_days=days,
        base_amount_paise=base,
        gst_rate_percent=settings.GST_RATE_PERCENT,
        gst_amount_paise=gst,
        total_amount_paise=base + gst,
        utr=f"UTR{uuid.uuid4().hex[:10].upper()}",
        payment_date=datetime.utcnow(),
        receipt_path=receipt_path or "uploads/payment_receipts/test.pdf",
        receipt_filename="test.pdf",
        status=status,
        submitted_at=datetime.utcnow(),
    )
    db.add(payment)
    db.commit()
    db.refresh(payment)
    return payment


def _granted(db, profile, days=30):
    """An already-verified window, for renewal/expiry setup."""
    now = datetime.utcnow()
    db.add(
        ProfileVisibility(
            profile_id=profile.id,
            owner_user_id=profile.user_id,
            plan=ProfileVisibilityPlan.monthly,
            period_days=days,
            base_amount_paise=100_000,
            gst_rate_percent=18,
            gst_amount_paise=18_000,
            total_amount_paise=118_000,
            utr=f"UTR{uuid.uuid4().hex[:10].upper()}",
            payment_date=now,
            receipt_path="uploads/payment_receipts/test.pdf",
            receipt_filename="test.pdf",
            status=ProfileVisibilityStatus.VERIFIED,
            starts_at=now,
            expires_at=now + timedelta(days=days),
        )
    )
    db.commit()


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=None)


def _discovered(api, buyer, company: str, vendor_type: str = "provider") -> list[str]:
    resp = api.get(
        "/marketplace/companies",
        params={"vendor_type": vendor_type, "search": company},
        headers=_token(buyer),
    )
    assert resp.status_code == 200, resp.text
    return [card.get("company_name") for card in resp.json()["data"]]


def _supply_listing(db, user: User, status=SupplyListingStatus.approved, days=20):
    expires_at = datetime.utcnow() + timedelta(days=days) if days is not None else None
    listing = SupplyListing(
        supplier_id=user.id,
        name=f"Supply {uuid.uuid4().hex[:8]}",
        category="Marine Supplies",
        status=status,
        expires_at=expires_at,
    )
    db.add(listing)
    db.commit()
    db.refresh(listing)
    return listing


def _service(db, user: User, is_active=True, days=20):
    now = datetime.utcnow()
    service = Service(
        provider_id=user.id,
        name=f"Service {uuid.uuid4().hex[:8]}",
        category="Hull & Underwater",
        description="Test service",
        status=(
            ServiceListingStatus.approved if is_active else ServiceListingStatus.archived
        ),
        is_active=is_active,
        expires_at=now + timedelta(days=days) if days is not None else None,
    )
    db.add(service)
    db.commit()
    db.refresh(service)
    return service


class TestSupplierLegacyListingVisibility:
    def test_approved_unexpired_listing_qualifies(self, api):
        db = TestingSessionLocal()
        supplier = _user(db, UserRole.supplier, "Approved Supply Marine", email_prefix="sup")
        buyer = _buyer(db)
        profile = _profile_of(db, supplier)
        listing = _supply_listing(db, supplier, status=SupplyListingStatus.approved, days=20)

        assert ProfileVisibilityService.legacy_listing_expiry(db, profile) == listing.expires_at
        state = ProfileVisibilityService.visibility_state(db, profile)
        assert state["is_visible"] is True
        assert state["source"] == "legacy_listing"
        assert state["expires_at"] == listing.expires_at
        assert "Approved Supply Marine" in _discovered(api, buyer, "Approved Supply Marine", "supplier")
        db.close()

    @pytest.mark.parametrize(
        "status",
        [SupplyListingStatus.archived, SupplyListingStatus.rejected, SupplyListingStatus.pending_review],
    )
    def test_non_approved_future_listing_does_not_qualify(self, api, status):
        db = TestingSessionLocal()
        company = f"{status.value.title()} Supply Marine"
        supplier = _user(db, UserRole.supplier, company, email_prefix="sup")
        buyer = _buyer(db)
        profile = _profile_of(db, supplier)
        _supply_listing(db, supplier, status=status, days=20)

        assert ProfileVisibilityService.legacy_listing_expiry(db, profile) is None
        state = ProfileVisibilityService.visibility_state(db, profile)
        assert state["is_visible"] is False
        assert state["source"] is None
        assert company not in _discovered(api, buyer, company, "supplier")
        db.close()

    def test_approved_but_expired_listing_does_not_qualify(self, api):
        db = TestingSessionLocal()
        supplier = _user(db, UserRole.supplier, "Expired Supply Marine", email_prefix="sup")
        buyer = _buyer(db)
        profile = _profile_of(db, supplier)
        _supply_listing(db, supplier, status=SupplyListingStatus.approved, days=-10)

        assert ProfileVisibilityService.legacy_listing_expiry(db, profile) is None
        state = ProfileVisibilityService.visibility_state(db, profile)
        assert state["is_visible"] is False
        assert state["source"] is None
        assert "Expired Supply Marine" not in _discovered(api, buyer, "Expired Supply Marine", "supplier")
        db.close()

    def test_another_qualifying_listing_preserves_visibility(self, api):
        db = TestingSessionLocal()
        supplier = _user(db, UserRole.supplier, "Mixed Supply Marine", email_prefix="sup")
        buyer = _buyer(db)
        profile = _profile_of(db, supplier)
        _supply_listing(db, supplier, status=SupplyListingStatus.archived, days=40)
        qualifying = _supply_listing(db, supplier, status=SupplyListingStatus.approved, days=20)

        expiry = ProfileVisibilityService.legacy_listing_expiry(db, profile)
        assert expiry == qualifying.expires_at
        state = ProfileVisibilityService.visibility_state(db, profile)
        assert state["is_visible"] is True
        assert state["source"] == "legacy_listing"
        assert state["expires_at"] == qualifying.expires_at
        assert "Mixed Supply Marine" in _discovered(api, buyer, "Mixed Supply Marine", "supplier")
        db.close()

    def test_independent_active_profile_plan_preserves_visibility(self, api):
        db = TestingSessionLocal()
        supplier = _user(db, UserRole.supplier, "Plan Supply Marine", email_prefix="sup")
        buyer = _buyer(db)
        profile = _profile_of(db, supplier)
        _supply_listing(db, supplier, status=SupplyListingStatus.archived, days=30)
        _granted(db, profile, days=30)

        state = ProfileVisibilityService.visibility_state(db, profile)
        assert state["is_visible"] is True
        assert state["source"] == "profile_plan"
        assert state["plan"] == "monthly"
        assert "Plan Supply Marine" in _discovered(api, buyer, "Plan Supply Marine", "supplier")
        db.close()

    def test_legacy_and_batch_states_agree_for_all_supplier_statuses(self):
        db = TestingSessionLocal()
        users = [
            _user(
                db,
                UserRole.supplier,
                f"Consistency {status.value} Supply",
                email_prefix="sup",
            )
            for status in (
                SupplyListingStatus.approved,
                SupplyListingStatus.archived,
                SupplyListingStatus.rejected,
                SupplyListingStatus.pending_review,
            )
        ]
        for user, status in zip(
            users,
            (
                SupplyListingStatus.approved,
                SupplyListingStatus.archived,
                SupplyListingStatus.rejected,
                SupplyListingStatus.pending_review,
            ),
        ):
            _supply_listing(db, user, status=status, days=20)
        expired = _user(db, UserRole.supplier, "Consistency expired Supply", email_prefix="sup")
        _supply_listing(db, expired, status=SupplyListingStatus.approved, days=-10)
        users.append(expired)
        profiles = [_profile_of(db, user) for user in users]

        batch = ProfileVisibilityService.visibility_states(db, profiles)
        for profile in profiles:
            single = ProfileVisibilityService.visibility_state(db, profile)
            assert batch[profile.id] == single
            expiry = ProfileVisibilityService.legacy_listing_expiry(db, profile)
            if expiry is None:
                assert single["source"] != "legacy_listing"
            else:
                assert single["source"] == "legacy_listing"
                assert single["expires_at"] == expiry

        assert batch[profiles[0].id]["is_visible"] is True
        for profile in profiles[1:]:
            assert batch[profile.id]["is_visible"] is False
        db.close()

    def test_existing_provider_visibility_remains_unaffected(self, api):
        db = TestingSessionLocal()
        buyer = _buyer(db)
        active_provider = _user(db, UserRole.provider, "Active Provider Marine", email_prefix="prov")
        archived_provider = _user(db, UserRole.provider, "Archived Provider Marine", email_prefix="prov")
        active_profile = _profile_of(db, active_provider)
        archived_profile = _profile_of(db, archived_provider)
        service = _service(db, active_provider, is_active=True, days=20)
        _service(db, archived_provider, is_active=False, days=20)

        assert ProfileVisibilityService.legacy_listing_expiry(db, active_profile) == service.expires_at
        active_state = ProfileVisibilityService.visibility_state(db, active_profile)
        assert active_state["is_visible"] is True
        assert active_state["source"] == "legacy_listing"
        assert ProfileVisibilityService.legacy_listing_expiry(db, archived_profile) is None
        assert ProfileVisibilityService.visibility_state(db, archived_profile)["is_visible"] is False
        assert "Active Provider Marine" in _discovered(api, buyer, "Active Provider Marine", "provider")
        assert "Archived Provider Marine" not in _discovered(
            api, buyer, "Archived Provider Marine", "provider"
        )
        db.close()


class TestVerificationWindow:
    def test_monthly_approval_grants_exactly_30_days(self, api):
        db = TestingSessionLocal()
        admin = _user(db, UserRole.admin, "Nhaav Admin", email_prefix="admin")
        vendor = _user(db, UserRole.provider, "Thirty Day Marine", email_prefix="prov")
        payment = _payment(db, _profile_of(db, vendor), plan="monthly")

        resp = api.post(f"/admin/profile-visibility/{payment.id}/verify", headers=_token(admin))
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "VERIFIED"
        start = _parse(body["starts_at"])
        end = _parse(body["expires_at"])
        assert end - start == timedelta(days=30)
        assert start <= datetime.utcnow() + timedelta(minutes=1)
        db.close()

    def test_annual_approval_grants_exactly_365_days(self, api):
        db = TestingSessionLocal()
        admin = _user(db, UserRole.admin, "Nhaav Admin", email_prefix="admin")
        vendor = _user(db, UserRole.provider, "Full Year Marine", email_prefix="prov")
        payment = _payment(db, _profile_of(db, vendor), plan="annual")

        resp = api.post(f"/admin/profile-visibility/{payment.id}/verify", headers=_token(admin))
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["plan"] == "annual"
        assert _parse(body["expires_at"]) - _parse(body["starts_at"]) == timedelta(days=365)
        db.close()

    def test_renewal_extends_the_running_window_instead_of_stacking(self, api):
        db = TestingSessionLocal()
        admin = _user(db, UserRole.admin, "Nhaav Admin", email_prefix="admin")
        vendor = _user(db, UserRole.provider, "Renewing Marine", email_prefix="prov")
        profile = _profile_of(db, vendor)
        _granted(db, profile, days=10)
        current = (
            db.query(ProfileVisibility)
            .filter(ProfileVisibility.profile_id == profile.id)
            .one()
        )
        current_expiry = current.expires_at

        payment = _payment(db, profile, plan="monthly")
        resp = api.post(f"/admin/profile-visibility/{payment.id}/verify", headers=_token(admin))
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert _parse(body["starts_at"]) == current_expiry
        assert _parse(body["expires_at"]) == current_expiry + timedelta(days=30)
        db.close()


class TestRejectionAndExpiry:
    def test_rejected_payment_activates_nothing(self, api):
        db = TestingSessionLocal()
        admin = _user(db, UserRole.admin, "Nhaav Admin", email_prefix="admin")
        vendor = _user(db, UserRole.provider, "Rejected Marine", email_prefix="prov")
        buyer = _buyer(db)
        payment = _payment(db, _profile_of(db, vendor))

        resp = api.post(
            f"/admin/profile-visibility/{payment.id}/reject",
            json={"reason": "Transfer not found on the bank statement"},
            headers=_token(admin),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "REJECTED"

        mine = api.get("/profile-visibility/mine", headers=_token(vendor))
        assert mine.status_code == 200, mine.text
        assert mine.json()["is_visible"] is False
        assert mine.json()["latest_payment"]["status"] == "REJECTED"
        assert mine.json()["latest_payment"]["rejection_reason"]
        assert "Rejected Marine" not in _discovered(api, buyer, "Rejected Marine")
        db.close()

    def test_expired_entitlement_disappears_from_discovery(self, api):
        db = TestingSessionLocal()
        vendor = _user(db, UserRole.provider, "Expiring Marine", email_prefix="prov")
        buyer = _buyer(db)
        profile = _profile_of(db, vendor)

        now = datetime.utcnow()
        db.add(
            ProfileVisibility(
                profile_id=profile.id,
                owner_user_id=vendor.id,
                plan=ProfileVisibilityPlan.monthly,
                period_days=30,
                base_amount_paise=100_000,
                gst_rate_percent=18,
                gst_amount_paise=18_000,
                total_amount_paise=118_000,
                utr=f"UTR{uuid.uuid4().hex[:10].upper()}",
                payment_date=now - timedelta(days=40),
                receipt_path="uploads/payment_receipts/test.pdf",
                receipt_filename="test.pdf",
                status=ProfileVisibilityStatus.VERIFIED,
                starts_at=now - timedelta(days=40),
                expires_at=now - timedelta(days=10),
            )
        )
        db.commit()

        assert "Expiring Marine" not in _discovered(api, buyer, "Expiring Marine")
        mine = api.get("/profile-visibility/mine", headers=_token(vendor))
        assert mine.status_code == 200, mine.text
        assert mine.json()["is_visible"] is False
        db.close()

    def test_missing_receipt_file_returns_404(self, api, tmp_path):
        db = TestingSessionLocal()
        admin = _user(db, UserRole.admin, "Nhaav Admin", email_prefix="admin")
        vendor = _user(db, UserRole.provider, "Lost Receipt Marine", email_prefix="prov")
        payment = _payment(db, _profile_of(db, vendor), receipt_path=str(tmp_path / "gone.pdf"))

        resp = api.get(f"/profile-visibility/{payment.id}/receipt", headers=_token(admin))
        assert resp.status_code == 404
        db.close()


class TestDatabaseIsolation:
    """The profile visibility lifecycle test must use the temporary database."""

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
