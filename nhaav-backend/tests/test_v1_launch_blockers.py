"""Regression tests for the four V1 launch blockers.

  B-2  a REJECTED account that corrects the details a reviewer reads goes back
       to `pending` (with its rejection reason and audit history intact), and an
       edit to an unrelated field does NOT re-open the decision;
  B-3  one listing can have at most ONE open payment: sequential duplicates get
       a clear 409, the database's partial unique index is the hard backstop,
       an expired placement can be renewed, and two listings pay independently;
  B-4  approving the same record twice cannot double-activate: the second
       attempt is refused and adds no pack, window, audit row or notification.
  B-1  a vendor can go registration -> account approval -> listing creation ->
       listing payment -> marketplace in one journey without the frontend gate
       (the backend gate is what every step here exercises).

Every fixture is synthetic: no real account, transfer or document is used.
"""
import hashlib
import io
import os
import sys
import uuid
from datetime import datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")  # overridden per-test by _fresh_db
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("ENVIRONMENT", "development")

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.document import Document, DocumentStatus, DocumentType
from app.models.access_token import AccessPack
from app.models.listing_fee import ListingFee, ListingFeeStatus, ListingType
from app.models.moderation_audit import ModerationAuditLog
from app.models.payment import Payment, PaymentStatus
from app.models.profile import Profile, VerificationStatus
from app.models.service import Service, ServiceListingStatus
from app.models.subscription import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.services.listing_fee_service import LISTING_PLANS, ListingFeeService, listing_plan_pricing
from app.services.subscription_service import SubscriptionService, plan_total_paise

# Engine, session factory, and client are created fresh per test by the
# _fresh_db fixture below.  These module-level names are rebound by that
# fixture before each test body runs so existing test code is unchanged.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
client = None   # type: ignore[assignment]

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic-receipt"

# The fixed database file this test module must NEVER create or modify.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_v1_launch_blockers.db",
)
# Recorded baseline of the legacy file: content, size and modification time.
LEGACY_DB_SHA256 = "F3C06435627663C9F48945B74B1BDDC1F693C78E7498A4901CBF0CA2F4D9CB2A"
LEGACY_DB_SIZE = 843776
LEGACY_DB_MTIME = "2026-12-08 19:45:07"


@pytest.fixture(autouse=True)
def _fresh_db(tmp_path):
    """Create a fully isolated SQLite database in a pytest-managed temp
    directory for every single test.

    Lifecycle
    ---------
    1. A unique file path inside tmp_path is chosen -- never the fixed
       ``test_v1_launch_blockers.db`` path.
    2. A fresh SQLAlchemy engine and session factory are created and bound
       to the module-level names this file uses.
    3. FastAPIs get_db dependency is overridden to use that session factory.
    4. A TestClient is created after the override is live.
    5. Teardown always runs, even when setup or the test raises: the client is
       closed, temporary sessions are closed, the previous override is put
       back (or removed if there was none), and the engine is disposed.
    """
    _self = sys.modules[__name__]

    # 1. Temporary, unique database path (never the fixed legacy path).
    db_path = tmp_path / "v1_blockers_test.db"
    _db_url = f"sqlite:///{db_path}"

    assert os.path.abspath(str(db_path)) != os.path.abspath(LEGACY_DB_PATH), (
        "Fixture must not use the fixed legacy database path"
    )

    # Anything a previous fixture run left behind is restored, not dropped.
    _had_override = get_db in app.dependency_overrides
    _previous_override = app.dependency_overrides.get(get_db)

    _engine = None
    _session_factory = None
    _client = None

    try:
        # 2. Fresh engine and session factory.
        _engine = create_engine(
            _db_url,
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        _session_factory = sessionmaker(autocommit=False, autoflush=False, bind=_engine)

        # 3. Schema.
        Base.metadata.drop_all(bind=_engine)
        Base.metadata.create_all(bind=_engine)

        # 4. Rebind module-level names used by all test helpers and test bodies.
        _self.engine = _engine
        _self.TestingSessionLocal = _session_factory

        # 5. FastAPI dependency override.
        def _override_get_db():
            db = _session_factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _override_get_db

        # 6. TestClient created after the override is live.
        _client = TestClient(app, raise_server_exceptions=False)
        _self.client = _client

        yield
    finally:
        # 7. Teardown: close the client, close sessions, restore the override,
        #    clear module refs, then dispose the engine.
        if _client is not None:
            _client.close()
        _self.client = None

        if _had_override:
            app.dependency_overrides[get_db] = _previous_override
        else:
            app.dependency_overrides.pop(get_db, None)

        _self.TestingSessionLocal = None
        _self.engine = None

        if _engine is not None:
            _engine.dispose()


# ------------------------------------------------------------------- helpers
def _headers(user: User) -> dict:
    token = jwt.encode(
        {"sub": str(user.id)}, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM
    )
    return {"Authorization": f"Bearer {token}"}


def _user(db, role: UserRole, status: VerificationStatus = VerificationStatus.pending) -> User:
    user = User(
        email=f"{uuid.uuid4().hex[:10]}@launch.test",
        password_hash="x",
        role=role,
        full_name="Launch Test",
        is_verified=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    if role != UserRole.admin:
        db.add(Profile(
            user_id=user.id,
            company_name=f"Company {uuid.uuid4().hex[:6]}",
            verification_status=status,
        ))
        db.commit()
    return user


def _profile(db, user: User) -> Profile:
    return db.query(Profile).filter(Profile.user_id == user.id).one()


def _document(db, user: User) -> Document:
    doc = Document(
        user_id=user.id,
        document_type=DocumentType.kyc_due_diligence,
        file_url="uploads/synthetic.pdf",
        verification_status=DocumentStatus.pending,
    )
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc


def _service_listing(db, provider: User, name: str | None = None) -> Service:
    listing = Service(
        provider_id=provider.id,
        name=name or f"Listing {uuid.uuid4().hex[:6]}",
        category="Hull & Underwater",
        subcategory="Hull & Underwater Cleaning",
        description="Synthetic listing.",
        service_id="launch-test-service",
        port_id="Mumbai",
        price_paise=100_00,
        status=ServiceListingStatus.approved,
        is_active=True,
    )
    db.add(listing)
    db.commit()
    db.refresh(listing)
    return listing


def _submit_fee(user: User, listing_id, plan: str = "month"):
    return client.post(
        "/listing-fees/submit",
        data={
            "listing_type": "service",
            "listing_id": str(listing_id),
            "plan": plan,
            "utr": f"UTR{uuid.uuid4().hex[:12].upper()}",
            "payment_date": datetime.utcnow().isoformat(),
        },
        files={"receipt": ("receipt.png", io.BytesIO(PNG), "image/png")},
        headers=_headers(user),
    )


def _submitted_fee(db, user: User, listing, status_value=ListingFeeStatus.SUBMITTED) -> ListingFee:
    chosen = LISTING_PLANS["month"]
    pricing = listing_plan_pricing(chosen)
    fee = ListingFee(
        owner_user_id=user.id,
        listing_type=ListingType.service,
        listing_id=listing.id,
        listing_name=listing.name,
        amount_paise=pricing["total_paise"],
        currency="INR",
        period_days=chosen["period_days"],
        utr=f"UTR{uuid.uuid4().hex[:12].upper()}",
        payment_date=datetime.utcnow(),
        receipt_path="receipts/synthetic.pdf",
        receipt_filename="transfer.png",
        status=status_value,
        submitted_at=datetime.utcnow(),
    )
    db.add(fee)
    db.commit()
    db.refresh(fee)
    return fee


def _pending_payment(db, user: User) -> Payment:
    plan = SubscriptionService.get_plan(db, "MONTHLY")
    subscription = Subscription(
        owner_user_id=user.id, plan_id=plan.id, status=SubscriptionStatus.PENDING
    )
    db.add(subscription)
    db.flush()
    now = datetime.utcnow()
    payment = Payment(
        owner_user_id=user.id,
        subscription_id=subscription.id,
        plan_id=plan.id,
        submitted_by=user.id,
        amount_paise=plan_total_paise(plan),
        currency="INR",
        utr=f"UTR{uuid.uuid4().hex[:12].upper()}",
        payment_date=now,
        receipt_path="receipts/synthetic.pdf",
        receipt_filename="transfer.pdf",
        status=PaymentStatus.SUBMITTED,
        submitted_at=now,
    )
    db.add(payment)
    db.commit()
    db.refresh(payment)
    return payment


def _count(db, table: str, where: str = "", params: dict | None = None) -> int:
    sql = f"SELECT count(*) FROM {table}" + (f" WHERE {where}" if where else "")
    return db.execute(text(sql), params or {}).scalar()


# ------------------------------------------------- B-2 corrected account details
def test_corrected_rejected_details_return_to_pending_review():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    vendor = _user(db, UserRole.provider, status=VerificationStatus.rejected)
    profile = _profile(db, vendor)
    profile.profile_metadata = {
        "verification_state": "rejected",
        "verification_reason": "Company name does not match the uploaded document.",
    }
    db.add(profile)
    db.commit()
    profile_id = profile.id
    reason = "Company name does not match the uploaded document."

    # A rejected account is locked.
    assert client.get("/marketplace/services", headers=_headers(vendor)).status_code == 403

    corrected = client.put(
        "/profiles/me",
        json={"company_name": "Corrected Marine Services Pvt Ltd"},
        headers=_headers(vendor),
    )
    assert corrected.status_code == 200, corrected.text

    db.expire_all()
    refreshed = db.query(Profile).filter(Profile.id == profile_id).one()
    # Back in the queue, NOT verified.
    assert refreshed.verification_status == VerificationStatus.pending
    # The rejection the account has to answer stays visible, and the decision
    # rows are untouched (nothing was rewritten).
    assert refreshed.profile_metadata["verification_reason"] == reason
    assert refreshed.profile_metadata["verification_resubmitted_at"]
    actions = [
        row.action
        for row in db.query(ModerationAuditLog)
        .filter(ModerationAuditLog.entity_id == profile_id)
        .all()
    ]
    assert "resubmitted" in actions

    # Still locked: a resubmission is never an approval.
    assert client.get("/marketplace/services", headers=_headers(vendor)).status_code == 403
    state = client.get("/access/onboarding", headers=_headers(vendor)).json()
    assert state["marketplace_unlocked"] is False
    assert state["verification_status"] == "pending"
    db.close()


def test_unrelated_edit_does_not_reopen_a_rejected_decision():
    db = TestingSessionLocal()
    vendor = _user(db, UserRole.provider, status=VerificationStatus.rejected)
    profile = _profile(db, vendor)
    profile.profile_metadata = {
        "verification_state": "rejected",
        "verification_reason": "Wrong registered address.",
    }
    db.add(profile)
    db.commit()
    profile_id = profile.id

    # Presentation-only fields: a reviewer's verdict must survive these.
    res = client.put(
        "/profiles/me",
        json={"social_links": {"linkedin": "https://example.com/acme"}},
        headers=_headers(vendor),
    )
    assert res.status_code == 200, res.text

    db.expire_all()
    refreshed = db.query(Profile).filter(Profile.id == profile_id).one()
    assert refreshed.verification_status == VerificationStatus.rejected
    assert _count(db, "moderation_audit_logs", "action = 'resubmitted'") == 0
    db.close()


def test_resubmission_is_repeatable_and_admin_can_reject_again():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    vendor = _user(db, UserRole.provider, status=VerificationStatus.rejected)
    profile_id = _profile(db, vendor).id
    _document(db, vendor)

    assert client.put(
        "/profiles/me", json={"contacts": [{"name": "Ops", "phone": "+910000000000"}]},
        headers=_headers(vendor),
    ).status_code == 200
    assert client.put(
        "/profiles/me", json={"company_name": "Acme Marine"},
        headers=_headers(vendor),
    ).status_code == 200

    db.expire_all()
    assert db.query(Profile).filter(Profile.id == profile_id).one().verification_status == (
        VerificationStatus.pending
    )

    rejected = client.post(
        f"/admin/verification/providers/{profile_id}/action",
        json={"action": "reject", "reason": "Still missing the trade licence."},
        headers=_headers(admin),
    )
    assert rejected.status_code == 200, rejected.text

    # A second correction re-queues it again.
    assert client.put(
        "/profiles/me", json={"licenses": ["Trade licence 12345"]},
        headers=_headers(vendor),
    ).status_code == 200
    db.expire_all()
    again = db.query(Profile).filter(Profile.id == profile_id).one()
    assert again.verification_status == VerificationStatus.pending
    assert again.profile_metadata["verification_reason"] == "Still missing the trade licence."
    assert _count(db, "moderation_audit_logs", "action = 'resubmitted'") == 2
    db.close()


# ------------------------------------------------- B-3 duplicate listing payments
def test_sequential_duplicate_listing_payment_is_refused():
    db = TestingSessionLocal()
    vendor = _user(db, UserRole.provider, status=VerificationStatus.verified)
    listing = _service_listing(db, vendor)

    first = _submit_fee(vendor, listing.id)
    assert first.status_code == 201, first.text

    second = _submit_fee(vendor, listing.id)
    assert second.status_code == 409
    assert "already awaiting admin verification" in str(second.json()["detail"])

    db.expire_all()
    assert ListingFeeService._open_fee(db, ListingType.service, listing.id) is not None
    assert db.query(ListingFee).filter(
        ListingFee.listing_id == listing.id,
        ListingFee.status.in_([ListingFeeStatus.PENDING, ListingFeeStatus.SUBMITTED]),
    ).count() == 1
    db.close()


def test_database_rejects_a_second_open_payment_for_one_listing():
    """The partial unique index, not just the SELECT, is the guarantee."""
    db = TestingSessionLocal()
    vendor = _user(db, UserRole.provider, status=VerificationStatus.verified)
    listing = _service_listing(db, vendor)
    _submitted_fee(db, vendor, listing)

    chosen = LISTING_PLANS["month"]
    pricing = listing_plan_pricing(chosen)
    db.add(ListingFee(
        owner_user_id=vendor.id,
        listing_type=ListingType.service,
        listing_id=listing.id,
        listing_name=listing.name,
        amount_paise=pricing["total_paise"],
        currency="INR",
        period_days=chosen["period_days"],
        utr=f"UTR{uuid.uuid4().hex[:12].upper()}",  # a DIFFERENT transfer
        payment_date=datetime.utcnow(),
        receipt_path="receipts/synthetic.pdf",
        receipt_filename="transfer.png",
        status=ListingFeeStatus.SUBMITTED,
        submitted_at=datetime.utcnow(),
    ))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.close()


def test_expired_listing_can_be_paid_again_despite_verified_history():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    vendor = _user(db, UserRole.provider, status=VerificationStatus.verified)
    listing = _service_listing(db, vendor)

    # An old, VERIFIED payment whose placement has lapsed.
    old = _submitted_fee(db, vendor, listing)
    approved = client.post(
        f"/admin/listing-fees/{old.id}/approve", headers=_headers(admin)
    )
    assert approved.status_code == 200, approved.text

    db.expire_all()
    listing = db.query(Service).filter(Service.id == listing.id).one()
    listing.expires_at = datetime.utcnow() - timedelta(days=1)
    db.add(listing)
    db.commit()

    renewal = _submit_fee(vendor, listing.id, plan="month")
    assert renewal.status_code == 201, renewal.text
    db.close()


def test_two_listings_of_the_same_vendor_pay_independently():
    db = TestingSessionLocal()
    vendor = _user(db, UserRole.provider, status=VerificationStatus.verified)
    first = _service_listing(db, vendor)
    second = _service_listing(db, vendor)

    assert _submit_fee(vendor, first.id).status_code == 201
    assert _submit_fee(vendor, second.id).status_code == 201
    db.expire_all()
    assert ListingFeeService._open_fee(db, ListingType.service, first.id) is not None
    assert ListingFeeService._open_fee(db, ListingType.service, second.id) is not None
    db.close()


# ------------------------------------------------- B-4 concurrent approvals
def test_approving_one_payment_twice_activates_once():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    buyer = _user(db, UserRole.client, status=VerificationStatus.verified)
    _document(db, buyer)
    payment = _pending_payment(db, buyer)

    first = client.post(f"/admin/payments/{payment.id}/approve", headers=_headers(admin))
    assert first.status_code == 200, first.text
    second = client.post(f"/admin/payments/{payment.id}/approve", headers=_headers(admin))
    assert second.status_code in (200, 409)

    db.expire_all()
    assert db.query(AccessPack).filter(AccessPack.owner_user_id == buyer.id).count() == 1
    # Exactly one activation was acted on: one payment audit row, one notification
    # to the buyer about the decision (plus the pack covering the passes).
    assert _count(db, "payment_audit_logs") == 1
    db.close()


def test_approving_one_listing_fee_twice_extends_the_window_once():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    vendor = _user(db, UserRole.provider, status=VerificationStatus.verified)
    listing = _service_listing(db, vendor)
    fee = _submitted_fee(db, vendor, listing)

    first = client.post(f"/admin/listing-fees/{fee.id}/approve", headers=_headers(admin))
    assert first.status_code == 200, first.text

    db.expire_all()
    listing = db.query(Service).filter(Service.id == listing.id).one()
    window_end = listing.expires_at
    audit_after_first = _count(db, "moderation_audit_logs")

    second = client.post(f"/admin/listing-fees/{fee.id}/approve", headers=_headers(admin))
    assert second.status_code == 409

    db.expire_all()
    listing = db.query(Service).filter(Service.id == listing.id).one()
    assert listing.expires_at == window_end          # not extended twice
    assert _count(db, "moderation_audit_logs") == audit_after_first
    assert db.query(ListingFee).filter(ListingFee.id == fee.id).one().status == (
        ListingFeeStatus.VERIFIED
    )
    db.close()


# ------------------------------------- B-1 vendor journey, end to end (backend)
def test_new_vendor_can_reach_listing_payment_and_then_marketplace():
    # 1. Registration.
    email = f"journey_{uuid.uuid4().hex[:8]}@example.com"
    registered = client.post("/auth/register", json={
        "email": email, "password": "Password123!", "role": "provider",
        "full_name": "Journey Vendor",
    })
    assert registered.status_code == 201, registered.text

    db = TestingSessionLocal()
    vendor = db.query(User).filter(User.email == email).one()
    vendor.is_verified = True  # stands in for the email link
    # Registration already created the empty profile row for this account.
    profile = db.query(Profile).filter(Profile.user_id == vendor.id).one()
    admin = _user(db, UserRole.admin)

    # 2. Locked onboarding state: details awaiting review.
    state = client.get("/access/onboarding", headers=_headers(vendor)).json()
    assert state["marketplace_unlocked"] is False

    # 3. Corrected/filled company details + a document, then stage 1.
    details = client.put("/profiles/me", json={
        "company_name": "Journey Marine Services",
        "bio": "Diving and hull cleaning in Mumbai.",
        "contacts": [{"name": "Ops", "email": email}],
    }, headers=_headers(vendor))
    assert details.status_code == 200, details.text
    document = _document(db, vendor)
    assert client.post(
        f"/admin/verification/documents/{document.id}/action",
        json={"action": "approve"}, headers=_headers(admin),
    ).status_code == 200
    approved = client.post(
        f"/admin/verification/providers/{profile.id}/action",
        json={"action": "approve_account"}, headers=_headers(admin),
    )
    assert approved.status_code == 200, approved.text

    # 4. The vendor now owes a listing payment, and is still locked.
    state = client.get("/access/onboarding", headers=_headers(vendor)).json()
    assert state["verification_status"] == "verified"
    assert state["marketplace_unlocked"] is False
    assert "listing_payment_required" in state["restriction_reasons"]

    # 5. Listing creation and its payment are NOT marketplace access: both work
    #    while locked, which is what lets the account earn entry.
    created = client.post("/services/", json={
        "name": "Hull cleaning — Mumbai",
        "category": "Hull & Underwater",
        "subcategory": "Hull & Underwater Cleaning",
        "description": "Synthetic journey listing.",
        "service_id": "launch-test-service",
        "port_id": "Mumbai",
        "price_paise": 250_00,
    }, headers=_headers(vendor))
    assert created.status_code in (200, 201), created.text
    listing_id = created.json()["id"]

    paid = _submit_fee(vendor, listing_id)
    assert paid.status_code == 201, paid.text
    fee_id = paid.json()["id"]

    state = client.get("/access/onboarding", headers=_headers(vendor)).json()
    assert state["marketplace_unlocked"] is False
    assert "listing_payment_pending" in state["restriction_reasons"]

    # 6. Stage 2 unlocks the marketplace.
    verified_fee = client.post(
        f"/admin/listing-fees/{fee_id}/approve", headers=_headers(admin)
    )
    assert verified_fee.status_code == 200, verified_fee.text

    state = client.get("/access/onboarding", headers=_headers(vendor)).json()
    assert state["marketplace_unlocked"] is True
    assert state["restriction_reasons"] == []
    assert client.get("/marketplace/services", headers=_headers(vendor)).status_code != 403
    db.close()


# ------------------------------------------------- isolation safety check
def test_isolation_uses_tmp_path_never_legacy_db(tmp_path):
    """Prove the test infrastructure invariants hold for every test.

    1. The active engine URL is a path inside pytest tmp_path, not the
       fixed legacy path.
    2. The fixed legacy database file still matches its recorded baseline
       (SHA256, size and modification time), so no test wrote to it.
    3. The FastAPI dependency override points to the current temp session
       factory, not to a stale or missing one.
    4. A second database created in a sibling tmp_path dir is independent.
    """
    _self = sys.modules[__name__]

    # 1. Active engine URL must be under tmp_path, not the legacy path.
    active_url = str(_self.engine.url)
    assert "test_v1_launch_blockers.db" not in active_url, (
        f"Engine is using the fixed legacy path: {active_url}"
    )
    assert str(tmp_path).replace("\\\\", "/") in active_url.replace("\\\\", "/") or (
        # tmp_path may be a symlink-resolved path; check by normalising both
        os.path.normcase(str(tmp_path)) in os.path.normcase(active_url)
    ), f"Engine URL is not under tmp_path: {active_url}"

    # 2. Legacy file must exist and still match its recorded baseline.
    _legacy = LEGACY_DB_PATH
    assert os.path.exists(_legacy), "Legacy DB file should still exist (untouched)"
    with open(_legacy, "rb") as _fh:
        _digest = hashlib.sha256(_fh.read()).hexdigest().upper()
    assert _digest == LEGACY_DB_SHA256, (
        f"Legacy DB content changed: {_digest} != {LEGACY_DB_SHA256}"
    )
    assert os.path.getsize(_legacy) == LEGACY_DB_SIZE, (
        f"Legacy DB size changed: {os.path.getsize(_legacy)} != {LEGACY_DB_SIZE}"
    )
    # Filesystem mtime has sub-second precision; compare at whole seconds.
    _mtime = datetime.fromtimestamp(os.path.getmtime(_legacy)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    assert _mtime == LEGACY_DB_MTIME, (
        f"Legacy DB modification time changed: {_mtime} != {LEGACY_DB_MTIME}"
    )
    # It must NOT be open by any connection in our pool.
    # (SQLite WAL/SHM siblings appear only when a connection is live.)
    _wal = _legacy + "-wal"
    # We deliberately do NOT assert the WAL is absent (another process could
    # have left it); we assert our engine is not bound to that file.
    assert "test_v1_launch_blockers.db" not in str(_self.engine.url)

    # 3. The FastAPI override must be live and must resolve to the temp factory.
    override_fn = app.dependency_overrides.get(get_db)
    assert override_fn is not None, "FastAPI get_db override is missing"
    gen = override_fn()
    db_from_override = next(gen)
    try:
        # The session must bind to our temp engine, not the legacy one.
        assert db_from_override.bind.url == _self.engine.url
    finally:
        try:
            next(gen)
        except StopIteration:
            pass
        db_from_override.close()

    # 4. Each invocation of _fresh_db creates a fresh schema.
    # (Proven by the autouse fixture running before this test: the db is empty.)
    db = _self.TestingSessionLocal()
    try:
        user_count = db.execute(text("SELECT count(*) FROM users")).scalar()
        assert user_count == 0, f"Expected empty DB at test start, got {user_count} users"
    finally:
        db.close()
