"""
F-1 regression: UTR uniqueness is enforced at the DATABASE level.

SECURITY_SIGNOFF_REPORT.md finding F-1: the service-level duplicate check has
a check-then-insert race — two concurrent submissions with the same reference
could both commit into PENDING. The unique partial index `ux_payments_live_utr`
(migration a0b1c2d3e4f5) closes it, and the service converts the resulting
IntegrityError into the SAME safe 409 the sequential check returns.

Business rules preserved (asserted below):
- sequential duplicate UTR -> 409 (unchanged shape)
- a REJECTED payment's reference may be re-submitted (correction flow)
- different UTRs submit independently
- exactly one payment survives a concurrent same-UTR race
"""
import hashlib
import io
import os
import threading
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.payment import Payment, PaymentStatus
from app.models.user import User, UserRole
from app.services.payment_service import PaymentService
from app.services.subscription_service import SubscriptionService
from app.utils.password import hash_password

# The database is a temporary file under pytest's tmp_path_factory. The engine
# and the session factory are bound to it inside setup_db, so no engine exists
# at import time and the protected ./test_f1_utr_race.db file is never opened,
# changed or deleted.
TMP_DB_NAME = "test_f1_utr_race_test.db"
engine = None  # type: ignore[assignment]
TestingSessionLocal = None  # type: ignore[assignment]
_TEMP_DB_PATH = None

# The fixed database file this module must never create or modify. Its parent is
# the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_f1_utr_race.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check in TestDatabaseIsolation.
LEGACY_DB_SHA256 = "9D8299FC638C8DFFE3BE574CCC2E62096EA52A50A21C795B7D5BC618F655464A"
LEGACY_DB_SIZE = 843776

PASSWORD = "Password123!"
OWNER_EMAIL = "f1_owner@nhaav.com"
ADMIN_EMAIL = "f1_admin@nhaav.com"


class _FakeUpload:
    """Minimal stand-in for the starlette UploadFile the service reads."""

    def __init__(self, filename="receipt.pdf", content_type="application/pdf"):
        self.filename = filename
        self.content_type = content_type
        self.file = io.BytesIO(b"%PDF-1.4 fake receipt")


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    """Bind the module, and all its tests, to one temporary SQLite database.

    The module shares one database on purpose: the owner and admin accounts and
    the seeded plan catalogue must stay visible to all six tests. Teardown
    restores the exact previous get_db override, disposes the temporary engine
    and clears the module globals, even when setup or a test fails.
    """
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    # Read before anything is installed, so teardown restores the exact previous
    # state, including "there was no override".
    _MISSING = object()
    previous = app.dependency_overrides.get(get_db, _MISSING)

    try:
        db_path = tmp_path_factory.mktemp("f1_utr_race") / TMP_DB_NAME
        _TEMP_DB_PATH = Path(db_path).resolve()
        assert str(_TEMP_DB_PATH) != os.path.abspath(LEGACY_DB_PATH), (
            "Fixture must not use the fixed legacy database path"
        )
        # Same SQLite settings as before: no same-thread check, and a 30s
        # timeout so the racing threads wait for the lock instead of failing.
        engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        TestingSessionLocal = sessionmaker(
            autocommit=False, autoflush=False, bind=engine
        )
        Base.metadata.create_all(bind=engine)  # includes ux_payments_live_utr
        app.dependency_overrides[get_db] = override_get_db

        db = TestingSessionLocal()
        try:
            db.add_all([
                User(email=OWNER_EMAIL, password_hash=hash_password(PASSWORD),
                     role=UserRole.client, is_verified=True),
                User(email=ADMIN_EMAIL, password_hash=hash_password(PASSWORD),
                     role=UserRole.admin, is_verified=True),
            ])
            db.commit()
            # Pre-seed the plan catalogue (as production startup does): two
            # concurrent create_subscription calls would otherwise race on the
            # plan seed itself — unrelated to F-1, which tests payment inserts.
            from app.services.subscription_service import SubscriptionService
            SubscriptionService.seed_plans(db)
            db.commit()
        finally:
            db.close()

        yield
    finally:
        try:
            if previous is _MISSING:
                app.dependency_overrides.pop(get_db, None)
            else:
                app.dependency_overrides[get_db] = previous
        finally:
            try:
                if engine is not None:
                    engine.dispose()
            finally:
                engine = None
                TestingSessionLocal = None
                _TEMP_DB_PATH = None


def _owner() -> User:
    db = TestingSessionLocal()
    try:
        return db.query(User).filter(User.email == OWNER_EMAIL).first()
    finally:
        db.close()


def _admin() -> User:
    db = TestingSessionLocal()
    try:
        return db.query(User).filter(User.email == ADMIN_EMAIL).first()
    finally:
        db.close()


def _submit(utr: str):
    """One submission attempt on its OWN session. Returns (payment, None) or
    (None, HTTPException). The owner is fetched INSIDE that session so the
    service's lazy relationship loads stay bound."""
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == OWNER_EMAIL).first()
        payment = PaymentService.submit_payment(
            db, user,
            plan_code="MONTHLY",
            utr=utr,
            payment_date=__import__("datetime").datetime(2026, 10, 8, 12, 0, 0),
            file=_FakeUpload(),
        )
        return payment, None
    except HTTPException as exc:
        db.rollback()
        return None, exc
    finally:
        db.close()


def _live_count(utr: str) -> int:
    # The service normalizes references (strip + upper); match that here.
    normalized = (utr or "").strip().upper()
    db = TestingSessionLocal()
    try:
        return db.query(Payment).filter(
            Payment.utr == normalized,
            Payment.status.in_(["PENDING", "SUBMITTED", "VERIFIED"]),
        ).count()
    finally:
        db.close()


class TestF1UtrDatabaseUniqueness:
    def test_concurrent_same_utr_exactly_one_wins(self):
        """Two simultaneous same-UTR submissions: exactly one payment exists
        afterwards and the loser receives the safe 409 (never a 500)."""
        utr = f"F1RACE-{uuid.uuid4().hex[:10]}"
        barrier = threading.Barrier(2)
        results = {}

        def attempt(tag):
            barrier.wait()  # maximize interleaving
            results[tag] = _submit(utr)

        threads = [threading.Thread(target=attempt, args=(t,)) for t in ("a", "b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        payments = [p for p, e in results.values() if p is not None]
        rejects = [e for p, e in results.values() if e is not None]

        assert len(results) == 2
        assert len(payments) == 1, f"expected one winner, got {len(payments)}"
        assert len(rejects) == 1, f"expected one loser, got {len(rejects)}"
        assert rejects[0].status_code == 409
        assert "already been submitted" in rejects[0].detail
        assert _live_count(utr) == 1

    def test_sequential_duplicate_still_409(self):
        """Existing behavior preserved: the second sequential submission of a
        live UTR gets the unchanged 409 from the service-level check."""
        utr = f"F1SEQ-{uuid.uuid4().hex[:10]}"
        first, err1 = _submit(utr)
        assert first is not None and err1 is None
        second, err2 = _submit(utr)
        assert second is None
        assert err2 is not None and err2.status_code == 409
        assert _live_count(utr) == 1

    def test_rejected_utr_can_be_resubmitted(self):
        """A REJECTED payment leaves the index scope: its reference may be
        corrected and re-submitted (existing correction flow)."""
        utr = f"F1REJ-{uuid.uuid4().hex[:10]}"
        payment, err = _submit(utr)
        assert payment is not None and err is None

        db = TestingSessionLocal()
        try:
            admin = db.query(User).filter(User.email == ADMIN_EMAIL).first()
            PaymentService.reject_payment(db, admin, payment.id, "Unclear receipt")
            db.commit()
        finally:
            db.close()

        resubmitted, err2 = _submit(utr)
        assert resubmitted is not None, f"resubmission should succeed: {err2}"
        assert err2 is None

    def test_different_utrs_both_accepted(self):
        """Legitimate distinct references never interfere."""
        a, err_a = _submit(f"F1DIFF-A-{uuid.uuid4().hex[:8]}")
        b, err_b = _submit(f"F1DIFF-B-{uuid.uuid4().hex[:8]}")
        assert a is not None and err_a is None
        assert b is not None and err_b is None
        assert a.utr != b.utr

    def test_cancelled_utr_can_be_resubmitted(self):
        """A CANCELLED payment also leaves the index scope."""
        utr = f"F1CXL-{uuid.uuid4().hex[:10]}"
        payment, err = _submit(utr)
        assert payment is not None
        db = TestingSessionLocal()
        try:
            row = db.query(Payment).filter(Payment.utr == utr.upper()).first()
            row.status = PaymentStatus.CANCELLED
            db.commit()
        finally:
            db.close()
        again, err2 = _submit(utr)
        assert again is not None and err2 is None

    def test_index_exists_in_metadata(self):
        """The unique partial index is part of the model metadata (so every
        create_all-built test database carries it)."""
        indexes = Payment.__table__.indexes
        names = {ix.name for ix in indexes}
        assert "ux_payments_live_utr" in names
        ix = next(ix for ix in indexes if ix.name == "ux_payments_live_utr")
        assert ix.unique


# ---------------------------------------------------------------------------
# Database isolation
# ---------------------------------------------------------------------------

class TestDatabaseIsolation:
    """The module must run on a temporary database, never on the fixed file."""

    def test_engine_points_to_temporary_db_and_legacy_file_is_untouched(self):
        active_path = Path(engine.url.database).resolve()
        assert _TEMP_DB_PATH is not None, "setup_db did not bind a temporary database"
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

        # The FastAPI dependency override must yield a session on that engine.
        override_fn = app.dependency_overrides.get(get_db)
        assert override_fn is not None, "FastAPI get_db override is missing"
        generator = override_fn()
        override_session = next(generator)
        try:
            assert override_session.bind.url == engine.url
        finally:
            generator.close()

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
