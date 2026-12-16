"""Service listings are unique per provider, service and port."""

import hashlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import Base, get_db

# Module globals are rebound by the isolation fixture below.
engine = None
TestingSessionLocal = None

# Temporary database used by this module's isolation fixture.
TMP_DB_NAME = "test_service_listings_test.db"
_TEMP_DB_PATH = None

# Fixed database this module must never open or modify.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_services_unit.db",
)
LEGACY_DB_SHA256 = "3A453BA4CD64740AEA68CC97B1AF93FFC6BCF725F318E3C8FD474D101E6F1492"
LEGACY_DB_SIZE = 843776


class _MailRecorder:
    """Records emails so tests can extract verification tokens honestly."""

    def __init__(self):
        self.sent = []

    def send(self, to_email, subject, body):
        self.sent.append({"to": to_email, "subject": subject, "body": body})


def _last_token(mailbox):
    """The token now travels only inside the link (no bare code line)."""
    import re

    body = mailbox.sent[-1]["body"]
    match = re.search(r"(?:verify_token|reset_token)=([^\s&\"']+)", body)
    assert match, f"no token in the delivered link: {body!r}"
    return match.group(1)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    # Route registration/verification emails through a recorder instead of
    # the console backend (tokens are never printed to stdout anymore).
    from app.services import email_service
    from unittest.mock import patch as _patch

    _MISSING = object()
    previous_engine = engine
    previous_session_local = TestingSessionLocal
    previous_override = app.dependency_overrides.get(get_db, _MISSING)

    mailbox = _MailRecorder()
    patcher = _patch.object(email_service, "get_email_backend", lambda: mailbox)
    temp_engine = None
    try:
        db_path = tmp_path_factory.mktemp("service_listings") / TMP_DB_NAME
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

        patcher.start()
        try:
            yield mailbox
        finally:
            patcher.stop()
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


def test_service_listing_uniqueness(setup_db):
    mailbox = setup_db
    client = TestClient(app)

    # 1. Register provider user
    reg_resp = client.post("/auth/register", json={
        "email": "provider_uniq@nhaav.com",
        "password": "Password123!",
        "role": "provider",
        "full_name": "Unique Provider",
        "phone": "9876543210"
    })
    assert reg_resp.status_code == 201

    verify_token = _last_token(mailbox)
    client.post("/auth/verify-email", json={"token": verify_token})

    # 2. Login to get access token
    login_resp = client.post("/auth/login", json={
        "email": "provider_uniq@nhaav.com",
        "password": "Password123!"
    })
    assert login_resp.status_code == 200
    access_token = login_resp.json()["access_token"]
    headers = {"Authorization": f"Bearer {access_token}"}

    # 3. Create Slot 1: Hydraulic Repairs → Mumbai Port
    payload1 = {
        "service_id": "Hydraulic Repairs",
        "port_id": "Mumbai Port",
        "name": "Hydraulic Repairs",
        "category": "Repairs & Maintenance",
        "description": "Hydraulic system repair at Mumbai",
        "pricing_model": "Quotation Based",
        "is_active": True
    }
    resp1 = client.post("/services/", json=payload1, headers=headers)
    assert resp1.status_code == 201
    data1 = resp1.json()
    assert data1["service_id"] == "Hydraulic Repairs"
    assert data1["port_id"] == "Mumbai Port"

    # 4. Create Slot 2: Hydraulic Repairs → Chennai Port (Different Port = Allowed)
    payload2 = {
        "service_id": "Hydraulic Repairs",
        "port_id": "Chennai Port",
        "name": "Hydraulic Repairs",
        "category": "Repairs & Maintenance",
        "description": "Hydraulic repairs at Chennai",
        "pricing_model": "Quotation Based",
        "is_active": True
    }
    resp2 = client.post("/services/", json=payload2, headers=headers)
    assert resp2.status_code == 201

    # 5. Create Slot 3: Electrical Repairs → Mumbai Port (Different Service = Allowed)
    payload3 = {
        "service_id": "Electrical Repairs",
        "port_id": "Mumbai Port",
        "name": "Electrical Repairs",
        "category": "Repairs & Maintenance",
        "description": "Electrical repairs at Mumbai",
        "pricing_model": "Quotation Based",
        "is_active": True
    }
    resp3 = client.post("/services/", json=payload3, headers=headers)
    assert resp3.status_code == 201

    # 6. DUPLICATE ATTEMPT: Hydraulic Repairs → Mumbai Port (SAME Provider + Service + Port = BLOCKED)
    resp_dup = client.post("/services/", json=payload1, headers=headers)
    assert resp_dup.status_code == 409
    assert "Duplicate listing" in resp_dup.json()["detail"]


class TestDatabaseIsolation:
    """The module must run against a temporary database."""

    def test_engine_points_to_temporary_database(self):
        assert _TEMP_DB_PATH is not None
        assert f"sqlite:///{_TEMP_DB_PATH}" == str(engine.url)

    def test_session_local_is_bound_to_temp_engine(self):
        assert TestingSessionLocal.kw["bind"] is engine

    def test_dependency_override_is_the_fixture_override(self):
        assert app.dependency_overrides[get_db] is override_get_db

    def test_legacy_fixed_database_is_unchanged(self):
        assert os.path.exists(LEGACY_DB_PATH), (
            f"Legacy DB is missing: {LEGACY_DB_PATH}"
        )
        assert os.path.getsize(LEGACY_DB_PATH) == LEGACY_DB_SIZE
        with open(LEGACY_DB_PATH, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest().upper()
        assert digest == LEGACY_DB_SHA256
