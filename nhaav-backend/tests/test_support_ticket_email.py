"""Support ticket intake → notification email.

Pins the operational contract that every in-app support ticket (and the general
queries the popup collects) is emailed to the platform support inbox,
``nhaavnotifications@gmail.com``. That address is configuration, not a literal sprinkled
through the code: it is ``SUPPORT_EMAIL`` in app/config.py and .env, so the
tests assert the configured value resolves to the real inbox AND that the
notification actually targets it.

Delivery is recorded, never performed: a recording backend stands in for
``get_email_backend`` exactly as tests/test_auth_flow.py does, so no SMTP
connection is opened.
"""
import hashlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import Base, get_db
from app.config import settings
from app.models.support_ticket import SupportTicket
from app.services.email_service import EmailDeliveryError

# Module globals are rebound by the isolation fixture below.
engine = None
TestingSessionLocal = None

# Temporary database used by this module's isolation fixture.
TMP_DB_NAME = "test_support_ticket_email_test.db"
_TEMP_DB_PATH = None

# Fixed database this module must never open or modify.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_support_ticket_email.db",
)
LEGACY_DB_SHA256 = "81D814CFB3BDE7503799DB2691A37F33E04263FEED808FF400C4E19019099802"
LEGACY_DB_SIZE = 843776


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    """Point the app at this module's own temporary database for its lifetime.

    ``app.dependency_overrides`` is process-global and other modules register an
    override at import time; setting (and restoring) it here keeps this module
    independent of collection order.
    """
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    _MISSING = object()
    previous_engine = engine
    previous_session_local = TestingSessionLocal
    previous_override = app.dependency_overrides.get(get_db, _MISSING)

    temp_engine = None
    try:
        db_path = tmp_path_factory.mktemp("support_ticket_email") / TMP_DB_NAME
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


class _RecordingBackend:
    """Captures rendered messages instead of sending them."""

    def __init__(self):
        self.sent = []

    def send(self, to_email, subject, body):
        self.sent.append({"to": to_email, "subject": subject, "body": body})
        return True


class _FailingBackend:
    """Simulates an unreachable SMTP server."""

    def send(self, to_email, subject, body):
        raise EmailDeliveryError("simulated transport failure")


@pytest.fixture()
def mailbox(monkeypatch):
    backend = _RecordingBackend()
    monkeypatch.setattr(
        "app.services.email_service.get_email_backend", lambda: backend
    )
    return backend


def _ticket_payload(**overrides):
    payload = {
        "name": "Ravi",
        "email": "ravi@example.com",
        "subject": "Cannot upload KYC document",
        "message": "The upload spins forever and never finishes.",
        "category": "technical",
    }
    payload.update(overrides)
    return payload


def test_support_inbox_is_configured_to_nhaav_notifications():
    # The operator-facing knob resolves to the real inbox by default.
    assert settings.SUPPORT_EMAIL == "nhaavnotifications@gmail.com"


def test_ticket_notification_is_emailed_to_the_support_inbox(mailbox):
    response = client.post("/support/tickets", json=_ticket_payload())
    assert response.status_code == 201, response.text

    ticket_number = response.json()["ticket_number"]
    assert len(mailbox.sent) == 1, "exactly one notification must be sent"

    message = mailbox.sent[-1]
    assert message["to"] == "nhaavnotifications@gmail.com"
    assert ticket_number in message["subject"]
    # The reporter's grievance subject is what support sees in the mail subject.
    assert message["subject"].endswith("Cannot upload KYC document")
    # The reporter's own details travel with the notification for context.
    assert "ravi@example.com" in message["body"]


def test_ticket_is_persisted_even_when_notification_fails(monkeypatch):
    monkeypatch.setattr(
        "app.services.email_service.get_email_backend", lambda: _FailingBackend()
    )
    response = client.post(
        "/support/tickets",
        json=_ticket_payload(subject="Payments query", message="A payment query that fails to notify."),
    )
    # Best-effort delivery: the request still succeeds and the ticket is stored.
    assert response.status_code == 201, response.text
    ticket_number = response.json()["ticket_number"]

    db = TestingSessionLocal()
    try:
        stored = (
            db.query(SupportTicket)
            .filter(SupportTicket.ticket_number == ticket_number)
            .one_or_none()
        )
    finally:
        db.close()
    assert stored is not None
    # The confirmation must not claim the team was emailed when it was not.
    assert "sent it" not in response.json()["message"].lower()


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
