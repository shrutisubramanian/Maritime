"""Regression tests for the anonymous procurement projection (M-1).

The public browse/detail endpoints must never serialize a client id, budget,
attachments or award state. These fields are available only to an eligible,
authenticated marketplace participant.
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
from app.models.request import RequestStatus, ServiceRequest
from app.models.user import User, UserRole
from app.utils.password import hash_password

engine = None
SessionLocal = None

# Temporary database used by this module's isolation fixture.
TMP_DB_NAME = "test_public_request_projection_test.db"
_TEMP_DB_PATH = None

# Fixed database this module must never open or modify.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_public_request_projection.db",
)
LEGACY_DB_SHA256 = "DB23E93466CB9D942C34279A28F56F5C0F1A5178FDD25D547B5264DD036AA2DE"
LEGACY_DB_SIZE = 843776


def override_get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    global engine, SessionLocal, _TEMP_DB_PATH

    _MISSING = object()
    previous_engine = engine
    previous_session_local = SessionLocal
    previous_override = app.dependency_overrides.get(get_db, _MISSING)

    temp_engine = None
    try:
        db_path = tmp_path_factory.mktemp("public_request_projection") / TMP_DB_NAME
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
        SessionLocal = temp_session_local
        app.dependency_overrides[get_db] = override_get_db

        db = SessionLocal()
        try:
            client = User(
                email=f"projection-{uuid.uuid4().hex[:8]}@example.com",
                password_hash=hash_password("Password123!"),
                role=UserRole.client,
                full_name="Projection Client",
                is_verified=True,
            )
            db.add(client)
            db.commit()
            db.refresh(client)
            open_request = ServiceRequest(
                client_id=client.id,
                title="Open public projection probe",
                service_type="Hull Inspection",
                port="Port of Rotterdam",
                description="Visible scope",
                budget=123456.0,
                attachments=["https://private.example.com/spec.pdf"],
                urgency="medium",
                status=RequestStatus.open,
            )
            awarded_request = ServiceRequest(
                client_id=client.id,
                title="Awarded public projection probe",
                service_type="Hull Inspection",
                port="Port of Rotterdam",
                description="Must not be public",
                budget=999.0,
                urgency="medium",
                status=RequestStatus.awarded,
            )
            db.add_all([open_request, awarded_request])
            db.commit()
            yield {
                "open_id": str(open_request.id),
                "awarded_id": str(awarded_request.id),
                "client_id": str(client.id),
            }
        finally:
            db.close()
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
                SessionLocal = previous_session_local
            finally:
                if temp_engine is not None:
                    temp_engine.dispose()
                _TEMP_DB_PATH = None


def test_anonymous_request_detail_omits_private_fields(setup_db):
    response = TestClient(app).get(f"/requests/{setup_db['open_id']}")
    assert response.status_code == 200, response.text
    payload = response.json()
    for private_field in ("budget", "attachments", "client_id", "selected_quotation_id"):
        assert private_field not in payload


def test_anonymous_request_list_omits_private_fields(setup_db):
    response = TestClient(app).get("/requests/?limit=50")
    assert response.status_code == 200, response.text
    rows = response.json()["data"]
    assert rows
    for row in rows:
        for private_field in ("budget", "attachments", "client_id", "selected_quotation_id"):
            assert private_field not in row


def test_anonymous_cannot_read_awarded_request(setup_db):
    response = TestClient(app).get(f"/requests/{setup_db['awarded_id']}")
    assert response.status_code == 404


def test_anonymous_client_id_filter_cannot_enumerate(setup_db):
    filtered = TestClient(app).get(
        f"/requests/?client_id={setup_db['client_id']}&limit=1"
    )
    unfiltered = TestClient(app).get("/requests/?limit=1")
    assert filtered.status_code == unfiltered.status_code == 200
    assert filtered.json()["total"] == unfiltered.json()["total"]


class TestDatabaseIsolation:
    """The public request projection test must use the temporary database."""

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

        session = SessionLocal()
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
