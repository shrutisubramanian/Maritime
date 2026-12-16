"""The account setup box: profile first, then payment, then review.

The box on the profile page walks a locked account through three stages and
must never skip one. These tests pin the server half of that contract — the
`profile_completed` / `profile_missing` fields of GET /access/onboarding and the
`next_step` ordering they drive:

  * a fresh account is asked for a company name, a contact with a phone number
    and a description BEFORE it is sent to billing, even if documents are in
  * saving those fields is what flips the stage — nothing is inferred locally
  * a partial profile reports exactly what is still missing
  * a vendor never sees a payment stage (no platform fee, no passes), only its
    documents and the admin review
"""
import hashlib
import os
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app
from app.models.document import Document, DocumentType
from app.models.profile import Profile, VerificationStatus
from app.models.user import User, UserRole
from app.utils.password import hash_password

engine = None
TestingSessionLocal = None

# Temporary database used by this module's isolation fixture.
TMP_DB_NAME = "test_profile_setup_box_test.db"
_TEMP_DB_PATH = None

# Fixed database this module must never open or modify.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_profile_setup_box.db",
)
LEGACY_DB_SHA256 = "E915F386B36D1287E0C21965357280ED906A234692BF281DF0E48D4FE6DDD4CD"
LEGACY_DB_SIZE = 843776

PASSWORD = "Password123!"
ALL_FIELDS = {"company_name", "contact_name", "contact_phone", "bio"}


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
        db_path = tmp_path_factory.mktemp("profile_setup_box") / TMP_DB_NAME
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


client = TestClient(app)


def _account(email: str, role: UserRole = UserRole.client) -> uuid.UUID:
    """A verified account with the empty profile registration provisions."""
    db = TestingSessionLocal()
    try:
        user = User(
            email=email,
            password_hash=hash_password(PASSWORD),
            role=role,
            full_name="Setup Box",
            is_verified=True,
        )
        db.add(user)
        db.flush()
        db.add(Profile(user_id=user.id))
        db.commit()
        return user.id
    finally:
        db.close()


def _headers(email: str) -> dict:
    resp = TestClient(app).post(
        "/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def _state(email: str) -> dict:
    resp = client.get("/access/onboarding", headers=_headers(email))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _add_document(email: str) -> None:
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == email).first()
        db.add(
            Document(
                user_id=user.id,
                document_type=DocumentType.cdc,
                file_url="https://storage.example.com/identity.pdf",
                name="Identity",
            )
        )
        db.commit()
    finally:
        db.close()


def _approve(email: str) -> None:
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == email).first()
        profile = db.query(Profile).filter(Profile.user_id == user.id).first()
        profile.verification_status = VerificationStatus.verified
        db.commit()
    finally:
        db.close()


def _save_profile(email: str, **fields):
    return client.put("/profiles/me", headers=_headers(email), json=fields)


COMPLETE_PROFILE = {
    "company_name": "Meridian Ship Management",
    "bio": "Technical management and procurement for bulk carriers.",
    "contacts": [{"name": "A. Menon", "phone": "+91 98765 43210"}],
}


def test_documents_alone_do_not_skip_the_profile_stage():
    """Uploading first must not move the account on to billing."""
    email = "box_docs_first@example.com"
    _account(email)
    _add_document(email)

    state = _state(email)
    assert state["documents_count"] == 1
    assert state["profile_completed"] is False
    assert set(state["profile_missing"]) == ALL_FIELDS
    assert state["payment_required"] is True
    # The client is asked for its profile, not its money.
    assert state["next_step"] == "complete_profile"


def test_saving_the_setup_fields_flips_the_stage_to_payment():
    email = "box_client@example.com"
    _account(email)
    _add_document(email)
    assert _state(email)["profile_completed"] is False

    saved = _save_profile(email, **COMPLETE_PROFILE)
    assert saved.status_code == 200, saved.text

    state = _state(email)
    assert state["profile_completed"] is True
    assert state["profile_missing"] == []
    # Profile in and documents in -> the fee is the only thing left before an
    # admin can approve (approval issues the passes the fee bought).
    assert state["next_step"] == "pay_subscription"
    assert state["marketplace_unlocked"] is False

    # The saved values are the ones the box collected.
    profile = client.get("/profiles/me", headers=_headers(email)).json()
    assert profile["company_name"] == COMPLETE_PROFILE["company_name"]
    assert profile["bio"] == COMPLETE_PROFILE["bio"]
    assert profile["contacts"][0]["phone"] == "+91 98765 43210"


def test_a_partial_profile_reports_exactly_what_is_missing():
    email = "box_partial@example.com"
    _account(email)
    _save_profile(email, company_name="Atlas Marine", contacts=[{"name": "R. Rao"}])

    state = _state(email)
    assert state["profile_completed"] is False
    assert set(state["profile_missing"]) == {"contact_phone", "bio"}
    assert state["next_step"] == "complete_profile"


def test_a_vendor_is_never_asked_for_a_platform_fee():
    email = "box_vendor@example.com"
    _account(email, role=UserRole.supplier)

    state = _state(email)
    assert state["profile_completed"] is False
    assert state["payment_required"] is False
    assert state["next_step"] == "complete_profile"

    assert _save_profile(email, **COMPLETE_PROFILE).status_code == 200
    state = _state(email)
    assert state["profile_completed"] is True
    # No fee and nothing uploaded yet: the reviewer still has nothing to read.
    assert state["payment_required"] is False
    assert state["next_step"] == "complete_profile"

    _add_document(email)
    state = _state(email)
    # V1: a vendor's account details are reviewed first, but the next action
    # it can take is paying for a listing (no platform fee, no passes).
    assert state["next_step"] == "pay_listing"
    assert state["marketplace_unlocked"] is False

    _approve(email)
    # A vendor's account details being approved does NOT unlock the marketplace: V1
    # pays per listing, so the listing payment is still owed (no platform fee).
    state = _state(email)
    assert state["marketplace_unlocked"] is False
    assert "listing_payment_required" in state["restriction_reasons"]


class TestDatabaseIsolation:
    """The profile setup box test must use the temporary database, not the fixed file."""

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
