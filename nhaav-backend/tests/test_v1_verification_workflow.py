"""V1 confirmed workflow: two-stage verification for clients AND vendors.

Pins the product rules implemented in this change:

  * a client registers, picks MONTHLY or ANNUAL, pays by bank transfer and
    uploads the receipt; a vendor picks a 1-month or 12-month LISTING plan
    (₹1,000 + GST / ₹10,000 + GST) instead of a platform fee;
  * STAGE 1 approves the account details and STAGE 2 approves the payment —
    in that order, and the second is impossible before the first;
  * marketplace access needs BOTH stages: the backend refuses it with 403;
  * approval is transactional (payment + subscription + pack + profile commit
    together) and idempotent (no second subscription, pack or placement);
  * an extra listing needs its own payment and its own window, which starts at
    ACTIVATION, never at submission.

Every fixture is synthetic: no real account, transfer or document is used.
"""
import hashlib
import io
import os
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")  # overridden per-test by _fresh_db
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("ENVIRONMENT", "development")

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.access_token import AccessToken
from app.models.document import Document, DocumentStatus, DocumentType
from app.models.listing_fee import ListingFee, ListingFeeStatus, ListingType
from app.models.payment import Payment, PaymentStatus
from app.models.profile import Profile, VerificationStatus
from app.models.service import Service, ServiceListingStatus
from app.models.subscription import Subscription, SubscriptionStatus
from app.models.user import User, UserRole
from app.services.listing_fee_service import ListingFeeService, listing_plan_pricing, LISTING_PLANS
from app.services.subscription_service import SubscriptionService, plan_total_paise

# The fixed database file this test module must NEVER create or modify.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_v1_verification_workflow.db",
)
# Recorded baseline of the fixed file: content, size and modification time.
LEGACY_DB_SHA256 = "45632B5B44DC2055428B44B91FE3B3EA772E050ED1EC299F719AD1589DDDFAC1"
LEGACY_DB_SIZE = 872448
LEGACY_DB_MTIME = "2026-12-08 19:45:30"

# Engine, session factory, and client are created fresh per test by the
# _fresh_db fixture below. These module-level names are rebound by that fixture
# before each test body runs, so existing test code is unchanged.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
client = None   # type: ignore[assignment]

PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic-receipt"


@pytest.fixture(autouse=True)
def _fresh_db(tmp_path):
    """Create a fully isolated SQLite database in tmp_path for every test.

    Lifecycle
    ---------
    1. A unique file path inside tmp_path is chosen -- never the fixed
       ``test_v1_verification_workflow.db`` path.
    2. A fresh engine and session factory are bound to the module globals.
    3. FastAPI's get_db dependency is overridden to that session factory.
    4. The TestClient is created after the override is live.
    5. Teardown always runs: the client is closed, the previous override is put
       back (or removed if there was none), and the engine is disposed.
    """
    _self = sys.modules[__name__]

    # 1. Temporary, unique database path (never the fixed legacy path).
    db_path = tmp_path / "v1_verification_workflow_test.db"
    assert os.path.abspath(str(db_path)) != os.path.abspath(LEGACY_DB_PATH), (
        "Fixture must not use the fixed legacy database path"
    )

    # Anything a previous fixture run installed is restored, not dropped.
    _had_override = get_db in app.dependency_overrides
    _previous_override = app.dependency_overrides.get(get_db)

    _engine = None
    _session_factory = None
    _client = None

    try:
        # 2. Fresh engine and session factory.
        _engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        _session_factory = sessionmaker(autocommit=False, autoflush=False, bind=_engine)

        # Schema.
        Base.metadata.drop_all(bind=_engine)
        Base.metadata.create_all(bind=_engine)

        # Rebind module-level names used by all test helpers and test bodies.
        _self.engine = _engine
        _self.TestingSessionLocal = _session_factory

        # 3. FastAPI dependency override.
        def _override_get_db():
            db = _session_factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _override_get_db

        # 4. TestClient created after the override is live. A forced failure must
        # be observable as a 5xx rather than raised into the test, so the
        # rollback assertions after it can run.
        _client = TestClient(app, raise_server_exceptions=False)
        _self.client = _client

        yield
    finally:
        # 5. Close the client, restore the override, clear module refs, then
        #    dispose the temporary engine.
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


def _user(db, role: UserRole, name: str = "Test User", approved: bool = False) -> User:
    user = User(
        email=f"{uuid.uuid4().hex[:10]}@v1.test",
        password_hash="x",
        role=role,
        full_name=name,
        is_verified=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    if role != UserRole.admin:
        db.add(Profile(
            user_id=user.id,
            company_name=f"{name} Co",
            verification_status=(
                VerificationStatus.verified if approved else VerificationStatus.pending
            ),
        ))
        db.commit()
    return user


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


def _pending_payment(db, user: User, plan_code: str = "MONTHLY") -> Payment:
    plan = SubscriptionService.get_plan(db, plan_code)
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


def _service_listing(db, provider: User) -> Service:
    listing = Service(
        provider_id=provider.id,
        name=f"V1 Service {uuid.uuid4().hex[:6]}",
        category="Hull & Underwater",
        subcategory="Hull & Underwater Cleaning",
        description="Synthetic listing for the workflow test.",
        service_id="v1-workflow-service",
        port_id="Mumbai",
        price_paise=100_00,
        status=ServiceListingStatus.approved,
        is_active=True,
    )
    db.add(listing)
    db.commit()
    db.refresh(listing)
    return listing


def _submit_fee(user: User, listing_id, plan: str = "month", utr: str | None = None):
    return client.post(
        "/listing-fees/submit",
        data={
            "listing_type": "service",
            "listing_id": str(listing_id),
            "plan": plan,
            "utr": utr or f"UTR{uuid.uuid4().hex[:12].upper()}",
            "payment_date": datetime.utcnow().isoformat(),
        },
        files={"receipt": ("receipt.png", io.BytesIO(PNG), "image/png")},
        headers=_headers(user),
    )


def _listed_pending_fee(db, user: User, listing, plan: str = "month", age_hours: int = 0):
    """A SUBMITTED listing fee, optionally submitted a while ago."""
    chosen = LISTING_PLANS[plan]
    pricing = listing_plan_pricing(chosen)
    submitted = datetime.utcnow() - timedelta(hours=age_hours)
    fee = ListingFee(
        owner_user_id=user.id,
        listing_type=ListingType.service,
        listing_id=listing.id,
        listing_name=listing.name,
        amount_paise=pricing["total_paise"],
        currency="INR",
        period_days=chosen["period_days"],
        utr=f"UTR{uuid.uuid4().hex[:12].upper()}",
        payment_date=submitted,
        receipt_path="receipts/synthetic.pdf",
        receipt_filename="transfer.png",
        status=ListingFeeStatus.SUBMITTED,
        submitted_at=submitted,
    )
    db.add(fee)
    db.commit()
    db.refresh(fee)
    return fee


# ---------------------------------------------------------------- 1. clients
def test_client_registration_and_monthly_annual_plan_selection():
    res = client.post("/auth/register", json={
        "email": f"v1_client_{uuid.uuid4().hex[:8]}@example.com",
        "password": "Password123!",
        "role": "client",
        "full_name": "V1 Client",
    })
    assert res.status_code == 201, res.text
    assert res.json()["role"] == "client"

    # A privileged role cannot be self-selected at registration.
    assert client.post("/auth/register", json={
        "email": f"v1_admin_{uuid.uuid4().hex[:8]}@example.com",
        "password": "Password123!",
        "role": "admin",
    }).status_code in (403, 422)

    db = TestingSessionLocal()
    buyer = _user(db, UserRole.client)
    plans = client.get("/subscription/plans", headers=_headers(buyer)).json()["plans"]
    by_code = {p["code"]: p for p in plans}
    assert {"MONTHLY", "ANNUAL"} <= set(by_code)
    assert by_code["MONTHLY"]["pass_count"] == 10
    assert by_code["ANNUAL"]["pass_count"] == 100
    assert by_code["ANNUAL"]["price_paise"] == 1_000_000
    db.close()


# ---------------------------------------------------------------- 2. vendors
def test_vendor_registration_and_listing_duration_selection():
    res = client.post("/auth/register", json={
        "email": f"v1_vendor_{uuid.uuid4().hex[:8]}@example.com",
        "password": "Password123!",
        "role": "provider",
        "full_name": "V1 Vendor",
    })
    assert res.status_code == 201, res.text
    assert res.json()["role"] == "provider"

    db = TestingSessionLocal()
    vendor = _user(db, UserRole.provider)
    body = client.get("/listing-fees/instructions", headers=_headers(vendor)).json()
    plans = {p["code"]: p for p in body["plans"]}
    rate = int(getattr(settings, "GST_RATE_PERCENT", 18))

    assert plans["month"]["base_amount_paise"] == 100_000          # ₹1,000 + GST
    assert plans["month"]["amount_paise"] == 100_000 * (100 + rate) // 100
    assert plans["month"]["period_days"] == 30
    assert plans["year"]["base_amount_paise"] == 1_000_000         # ₹10,000 + GST
    assert plans["year"]["amount_paise"] == 1_000_000 * (100 + rate) // 100
    assert plans["year"]["period_days"] == 365
    db.close()


# ----------------------------------------------------- 3. client marketplace
def test_client_cannot_access_marketplace_before_both_approvals():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    buyer = _user(db, UserRole.client, approved=True)  # stage 1 already done
    headers = _headers(buyer)
    admin_headers = _headers(admin)

    # Account approved, no payment at all: still locked.
    locked = client.get("/marketplace/services", headers=headers)
    assert locked.status_code == 403
    assert locked.json()["detail"]["code"] == "onboarding_incomplete"

    # A SUBMITTED transfer is not an approval.
    payment = _pending_payment(db, buyer)
    assert client.get("/marketplace/services", headers=headers).status_code == 403

    approved = client.post(f"/admin/payments/{payment.id}/approve", headers=admin_headers)
    assert approved.status_code == 200, approved.text

    db.expire_all()
    assert db.query(Payment).filter(Payment.id == payment.id).one().status == (
        PaymentStatus.VERIFIED
    )
    # The ONBOARDING gate is open now (both stages passed). The account is
    # entitled, so the marketplace asks it to start a pass session — that is the
    # 401 from the access-session layer, never the 403 of a locked account.
    state = client.get("/access/onboarding", headers=headers).json()
    assert state["marketplace_unlocked"] is True
    assert state["restriction_reasons"] == []
    assert client.get("/marketplace/services", headers=headers).status_code != 403
    db.close()


# ----------------------------------------------------- 4. vendor marketplace
def test_vendor_cannot_access_marketplace_before_both_approvals():
    db = TestingSessionLocal()
    vendor = _user(db, UserRole.provider, approved=True)  # stage 1 done
    headers = _headers(vendor)
    listing = _service_listing(db, vendor)

    # No paid placement yet: the vendor's access stays locked.
    locked = client.get("/marketplace/services", headers=headers)
    assert locked.status_code == 403
    assert "listing_payment_required" in locked.json()["detail"]["reasons"]

    # Submitted is not verified either.
    _listed_pending_fee(db, vendor, listing)
    pending = client.get("/marketplace/services", headers=headers)
    assert pending.status_code == 403
    assert "listing_payment_pending" in pending.json()["detail"]["reasons"]
    db.close()


# --------------------------------------------------- 5. stage order enforced
def test_admin_cannot_approve_payment_before_account_details():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    buyer = _user(db, UserRole.client)  # account details still PENDING
    _document(db, buyer)
    payment = _pending_payment(db, buyer)

    blocked = client.post(
        f"/admin/payments/{payment.id}/approve", headers=_headers(admin)
    )
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "account_verification_required"

    db.expire_all()
    assert db.query(Payment).filter(Payment.id == payment.id).one().status == (
        PaymentStatus.SUBMITTED
    )
    assert db.query(AccessToken).filter(AccessToken.owner_user_id == buyer.id).count() == 0
    db.close()


# ------------------------------------------------ 6. rejected account details
def test_rejected_account_details_keep_the_account_restricted():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    buyer = _user(db, UserRole.client)
    profile = db.query(Profile).filter(Profile.user_id == buyer.id).one()
    _document(db, buyer)
    payment = _pending_payment(db, buyer)
    admin_headers = _headers(admin)

    rejected = client.post(
        f"/admin/verification/providers/{profile.id}/action",
        json={"action": "reject", "reason": "Company registration document is unreadable"},
        headers=admin_headers,
    )
    assert rejected.status_code == 200, rejected.text

    # Stage 2 stays closed while stage 1 is rejected.
    blocked = client.post(f"/admin/payments/{payment.id}/approve", headers=admin_headers)
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "account_verification_required"

    assert client.get("/marketplace/services", headers=_headers(buyer)).status_code == 403

    # Correcting the details and resubmitting works: the reviewer can approve.
    db.expire_all()
    assert db.query(Profile).filter(Profile.id == profile.id).one().verification_status == (
        VerificationStatus.rejected
    )
    reapproved = client.post(
        f"/admin/verification/providers/{profile.id}/action",
        json={"action": "approve_account"},
        headers=admin_headers,
    )
    assert reapproved.status_code == 200, reapproved.text
    db.expire_all()
    assert db.query(Profile).filter(Profile.id == profile.id).one().verification_status == (
        VerificationStatus.verified
    )
    db.close()


# ------------------------------------------------------- 7. rejected payment
def test_rejected_payment_keeps_the_account_restricted():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    buyer = _user(db, UserRole.client, approved=True)
    payment = _pending_payment(db, buyer)
    admin_headers = _headers(admin)

    rejected = client.post(
        f"/admin/payments/{payment.id}/reject",
        json={"reason": "UTR does not match any credited transfer"},
        headers=admin_headers,
    )
    assert rejected.status_code == 200, rejected.text

    db.expire_all()
    assert db.query(Payment).filter(Payment.id == payment.id).one().status == (
        PaymentStatus.REJECTED
    )
    assert db.query(AccessToken).filter(AccessToken.owner_user_id == buyer.id).count() == 0
    assert client.get("/marketplace/services", headers=_headers(buyer)).status_code == 403

    # Already-rejected money cannot be approved after the fact.
    again = client.post(f"/admin/payments/{payment.id}/approve", headers=admin_headers)
    assert again.status_code == 409
    db.close()


# ------------------------------------------- 8. corrected proof, same reference
def test_corrected_payment_proof_can_be_resubmitted():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    buyer = _user(db, UserRole.client, approved=True)
    payment = _pending_payment(db, buyer)
    admin_headers = _headers(admin)

    assert client.post(
        f"/admin/payments/{payment.id}/reject",
        json={"reason": "Receipt does not show the transfer"},
        headers=admin_headers,
    ).status_code == 200

    # The rejected reference is released, so the account can correct and retry.
    resubmitted = client.post(
        "/payments/submit",
        data={
            "plan_code": "MONTHLY",
            "utr": payment.utr,
            "payment_date": datetime.utcnow().date().isoformat(),
        },
        files={"receipt": ("corrected.png", io.BytesIO(PNG), "image/png")},
        headers=_headers(buyer),
    )
    assert resubmitted.status_code == 201, resubmitted.text
    assert resubmitted.json()["status"] == "SUBMITTED"
    assert resubmitted.json()["id"] != str(payment.id)
    db.close()


# --------------------------------------------- 9. client plan after approval
def test_client_receives_the_subscription_they_paid_for():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    buyer = _user(db, UserRole.client, approved=True)
    payment = _pending_payment(db, buyer, plan_code="ANNUAL")

    approved = client.post(
        f"/admin/payments/{payment.id}/approve", headers=_headers(admin)
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["total_passes"] == 100

    db.expire_all()
    subscription = db.query(Subscription).filter(
        Subscription.id == payment.subscription_id
    ).one()
    assert subscription.status == SubscriptionStatus.ACTIVE
    assert subscription.expires_at - subscription.starts_at >= timedelta(days=360)
    assert db.query(AccessToken).filter(AccessToken.owner_user_id == buyer.id).count() == 100
    db.close()


# ------------------------------------------ 10/11. listing duration + start
def test_vendor_listing_gets_the_paid_duration_starting_at_activation():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    vendor = _user(db, UserRole.provider, approved=True)
    listing = _service_listing(db, vendor)
    # Submitted five days ago: the window must NOT be back-dated to it.
    fee = _listed_pending_fee(db, vendor, listing, plan="year", age_hours=120)

    before = datetime.utcnow()
    approved = client.post(
        f"/admin/listing-fees/{fee.id}/approve", params={"period": "year"},
        headers=_headers(admin),
    )
    assert approved.status_code == 200, approved.text

    db.expire_all()
    stored = db.query(ListingFee).filter(ListingFee.id == fee.id).one()
    assert stored.status == ListingFeeStatus.VERIFIED
    assert stored.starts_at >= before - timedelta(seconds=5)
    assert stored.expires_at - stored.starts_at == timedelta(days=365)
    assert stored.submitted_at < stored.starts_at

    db.refresh(listing)
    assert listing.expires_at == stored.expires_at
    assert ListingFeeService.is_live(listing)
    db.close()


# --------------------------------------- 12. additional listings pay for themselves
def test_additional_vendor_listing_needs_its_own_payment():
    db = TestingSessionLocal()
    vendor = _user(db, UserRole.provider, approved=True)
    first = _service_listing(db, vendor)
    second = _service_listing(db, vendor)

    res = _submit_fee(vendor, first.id, plan="month")
    assert res.status_code == 201, res.text
    first_fee = db.query(ListingFee).filter(ListingFee.id == uuid.UUID(res.json()["id"])).one()

    admin = _user(db, UserRole.admin)
    assert client.post(
        f"/admin/listing-fees/{first_fee.id}/approve", headers=_headers(admin)
    ).status_code == 200

    db.expire_all()
    db.refresh(first)
    db.refresh(second)
    assert ListingFeeService.is_live(first)
    assert not ListingFeeService.is_live(second), "a second listing is not covered"
    assert ListingFeeService._live_fee(db, ListingType.service, second.id) is None

    # And it cannot be paid twice over one placement.
    assert _submit_fee(vendor, first.id).status_code == 409
    db.close()


# ------------------------------------------------- 13. retries are idempotent
def test_repeated_approvals_create_no_duplicates():
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    buyer = _user(db, UserRole.client, approved=True)
    payment = _pending_payment(db, buyer)
    admin_headers = _headers(admin)

    first = client.post(f"/admin/payments/{payment.id}/approve", headers=admin_headers)
    assert first.status_code == 200, first.text
    second = client.post(f"/admin/payments/{payment.id}/approve", headers=admin_headers)
    assert second.status_code == 200, second.text
    assert second.json()["already_processed"] is True

    db.expire_all()
    assert db.query(Subscription).filter(
        Subscription.owner_user_id == buyer.id
    ).count() == 1
    assert db.query(AccessToken).filter(AccessToken.owner_user_id == buyer.id).count() == 10

    # The same holds for a listing payment.
    vendor = _user(db, UserRole.provider, approved=True)
    listing = _service_listing(db, vendor)
    fee = _listed_pending_fee(db, vendor, listing)
    ok = client.post(f"/admin/listing-fees/{fee.id}/approve", headers=admin_headers)
    assert ok.status_code == 200, ok.text
    again = client.post(f"/admin/listing-fees/{fee.id}/approve", headers=admin_headers)
    assert again.status_code == 409
    db.expire_all()
    assert db.query(ListingFee).filter(
        ListingFee.owner_user_id == vendor.id,
        ListingFee.status == ListingFeeStatus.VERIFIED,
    ).count() == 1
    db.close()


# ------------------------------------------- 14. forced failure rolls back all
def test_forced_failure_during_final_approval_rolls_back_everything(monkeypatch):
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    buyer = _user(db, UserRole.client)  # stage 1 not yet done: the combined path
    profile = db.query(Profile).filter(Profile.user_id == buyer.id).one()
    _document(db, buyer)
    payment = _pending_payment(db, buyer)

    def _boom(*args, **kwargs):
        raise RuntimeError("forced activation failure")

    monkeypatch.setattr(SubscriptionService, "activate_subscription", staticmethod(_boom))

    failed = client.post(
        f"/admin/verification/providers/{profile.id}/action",
        json={"action": "approve"},
        headers=_headers(admin),
    )
    assert failed.status_code >= 500

    db.expire_all()
    # NOTHING half-applied: no verified payment, no approved profile, no pack,
    # no active subscription — the account is exactly where it started.
    assert db.query(Payment).filter(Payment.id == payment.id).one().status == (
        PaymentStatus.SUBMITTED
    )
    assert db.query(Profile).filter(Profile.id == profile.id).one().verification_status == (
        VerificationStatus.pending
    )
    assert db.query(AccessToken).filter(AccessToken.owner_user_id == buyer.id).count() == 0
    assert db.query(Subscription).filter(
        Subscription.id == payment.subscription_id
    ).one().status == SubscriptionStatus.PENDING
    db.close()


# --------------------------------------------- 15. receipts and authorization
def test_unauthorized_users_cannot_read_receipts_or_approve_payments(tmp_path):
    db = TestingSessionLocal()
    admin = _user(db, UserRole.admin)
    owner = _user(db, UserRole.client, approved=True)
    stranger = _user(db, UserRole.client, approved=True)
    payment = _pending_payment(db, owner)

    receipt = tmp_path / "receipt.png"
    receipt.write_bytes(PNG)
    payment.receipt_path = str(receipt)
    db.commit()

    path = f"/payments/{payment.id}/receipt"
    assert client.get(path, headers=_headers(owner)).status_code == 200
    assert client.get(path, headers=_headers(admin)).status_code == 200
    assert client.get(path, headers=_headers(stranger)).status_code == 404
    assert client.get(path).status_code == 401

    approve_path = f"/admin/payments/{payment.id}/approve"
    assert client.post(approve_path, headers=_headers(stranger)).status_code == 403
    assert client.post(approve_path, headers=_headers(owner)).status_code == 403

    db.expire_all()
    assert db.query(Payment).filter(Payment.id == payment.id).one().status == (
        PaymentStatus.SUBMITTED
    )
    db.close()


# ------------------------------------------------- isolation safety check
def test_isolation_uses_tmp_path_never_legacy_db(tmp_path):
    """Prove the test infrastructure invariants hold for every test.

    1. The active engine points at a file inside pytest tmp_path, never at
       the fixed ``test_v1_verification_workflow.db``.
    2. The fixed database file still matches its recorded baseline (SHA256,
       size and modification time), so no test wrote to it.
    3. The FastAPI dependency override resolves to the temporary factory.
    4. Each test starts with an empty database.
    """
    _self = sys.modules[__name__]

    # 1. Active engine URL must be under tmp_path, not the legacy path.
    active_url = str(_self.engine.url)
    assert "test_v1_verification_workflow.db" not in active_url, (
        f"Engine is using the fixed legacy path: {active_url}"
    )
    _db_file = Path(active_url.removeprefix("sqlite:///")).resolve()
    assert tmp_path.resolve() in _db_file.parents, (
        f"Engine URL is not under tmp_path: {active_url}"
    )

    # 2. The fixed file must exist and still match its recorded baseline.
    assert os.path.exists(LEGACY_DB_PATH), "Legacy DB file should still exist (untouched)"
    with open(LEGACY_DB_PATH, "rb") as _fh:
        _digest = hashlib.sha256(_fh.read()).hexdigest().upper()
    assert _digest == LEGACY_DB_SHA256, (
        f"Legacy DB content changed: {_digest} != {LEGACY_DB_SHA256}"
    )
    assert os.path.getsize(LEGACY_DB_PATH) == LEGACY_DB_SIZE, (
        f"Legacy DB size changed: {os.path.getsize(LEGACY_DB_PATH)} != {LEGACY_DB_SIZE}"
    )
    # Filesystem mtime has sub-second precision; compare at whole seconds.
    _mtime = datetime.fromtimestamp(os.path.getmtime(LEGACY_DB_PATH)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    assert _mtime == LEGACY_DB_MTIME, (
        f"Legacy DB modification time changed: {_mtime} != {LEGACY_DB_MTIME}"
    )

    # 3. The override must resolve to the temporary engine, not the legacy one.
    override_fn = app.dependency_overrides.get(get_db)
    assert override_fn is not None, "FastAPI get_db override is missing"
    gen = override_fn()
    db_from_override = next(gen)
    try:
        assert db_from_override.bind.url == _self.engine.url
    finally:
        try:
            next(gen)
        except StopIteration:
            pass
        db_from_override.close()

    # 4. The autouse fixture ran first, so the database must be empty.
    db = _self.TestingSessionLocal()
    try:
        for table in Base.metadata.tables:
            count = db.execute(text(f"SELECT count(*) FROM {table}")).scalar()
            assert count == 0, f"Expected empty {table}, got {count} rows"
    finally:
        db.close()
