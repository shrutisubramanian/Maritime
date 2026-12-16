"""Website contact form (Services page) → services@nhaav.com.

The contact form is a real intake, not decoration: every enquiry is persisted as
a ticket AND emailed to ``CONTACT_EMAIL`` (services@nhaav.com). ``CONTACT_EMAIL``
is configuration, so these tests assert the default resolves to the real address
and that the notification actually targets it — a silent redirect to the support
inbox would leave sales enquiries unanswered.

Delivery is recorded, never performed: a recording backend stands in for
``get_email_backend`` exactly as tests/test_support_ticket_email.py does.
"""
import hashlib
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.support_ticket import SupportTicket
from app.services.email_service import EmailDeliveryError

# The database is a temporary file under pytest's tmp_path_factory. The engine
# and the session factory are bound to it inside _isolated_db, so no engine
# exists at import time and the protected ./test_contact_enquiry.db file is
# never opened, changed or deleted.
TMP_DB_NAME = "test_contact_enquiry_test.db"
engine = None  # type: ignore[assignment]
TestingSessionLocal = None  # type: ignore[assignment]
_TEMP_DB_PATH = None
client = None

# The fixed database file this module must never create or modify. Its parent is
# the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_contact_enquiry.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check in TestDatabaseIsolation.
LEGACY_DB_SHA256 = "1E9FE0EC0C771F97853079E25FE22F35306CD6C653CE91D041923B62FD1CC56A"
LEGACY_DB_SIZE = 843776


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def _isolated_db(tmp_path_factory):
    """Bind the module, and all its tests, to one temporary SQLite database.

    The module shares one database on purpose, so the stored tickets stay
    visible across tests. Teardown restores the exact previous get_db override,
    disposes the temporary engine and clears the module globals, even when a
    test fails.
    """
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    # Read before anything is installed, so teardown restores the exact previous
    # state, including "there was no override".
    _MISSING = object()
    previous = app.dependency_overrides.get(get_db, _MISSING)

    try:
        db_path = tmp_path_factory.mktemp("contact_enquiry") / TMP_DB_NAME
        _TEMP_DB_PATH = Path(db_path).resolve()
        assert str(_TEMP_DB_PATH) != os.path.abspath(LEGACY_DB_PATH), (
            "Fixture must not use the fixed legacy database path"
        )
        engine = create_engine(
            f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
        )
        TestingSessionLocal = sessionmaker(
            autocommit=False, autoflush=False, bind=engine
        )
        Base.metadata.create_all(bind=engine)
        # Installed here, before any TestClient request, never at import time.
        app.dependency_overrides[get_db] = override_get_db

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


@pytest.fixture(scope="module", autouse=True)
def _client(_isolated_db):
    """One shared TestClient, built after the override and closed on teardown.

    The tests use the module-level ``client`` name, so the fixture binds it and
    clears it again, instead of changing every test signature.
    """
    global client

    created = TestClient(app)
    client = created
    try:
        yield created
    finally:
        client = None
        created.close()


class _RecordingBackend:
    def __init__(self):
        self.sent = []

    def send(self, to_email, subject, body):
        self.sent.append({"to": to_email, "subject": subject, "body": body})
        return True


class _FailingBackend:
    def send(self, to_email, subject, body):
        raise EmailDeliveryError("simulated transport failure")


@pytest.fixture()
def mailbox(monkeypatch):
    backend = _RecordingBackend()
    monkeypatch.setattr(
        "app.services.email_service.get_email_backend", lambda: backend
    )
    return backend


def _enquiry_payload(**overrides):
    payload = {
        "name": "Priya Nair",
        "email": "priya@shippingline.example",
        "company": "Nair Ship Management",
        "phone": "+91 98765 43210",
        "inquiry_type": "buyer",
        "subject": "Draft survey coverage at Chennai",
        "message": "We need draft surveys at Chennai for two bulkers next week.",
    }
    payload.update(overrides)
    return payload


def test_contact_inbox_defaults_to_services_at_nhaav():
    assert settings.CONTACT_EMAIL == "services@nhaav.com"
    # Sales enquiries and support tickets are deliberately different inboxes.
    assert settings.CONTACT_EMAIL != settings.SUPPORT_EMAIL


def test_enquiry_is_emailed_to_the_services_inbox(mailbox):
    response = client.post("/support/contact", json=_enquiry_payload())
    assert response.status_code == 201, response.text

    reference = response.json()["ticket_number"]
    assert len(mailbox.sent) == 1, "exactly one notification must be sent"

    message = mailbox.sent[-1]
    assert message["to"] == "services@nhaav.com"
    assert reference in message["subject"]
    assert message["subject"].endswith("Draft survey coverage at Chennai")
    # The details the team needs to reply travel with the notification.
    assert "priya@shippingline.example" in message["body"]
    assert "Nair Ship Management" in message["body"]
    assert "+91 98765 43210" in message["body"]
    assert "Enquiry type: buyer" in message["body"]


def test_enquiry_is_stored_even_when_the_mail_fails(monkeypatch):
    monkeypatch.setattr(
        "app.services.email_service.get_email_backend", lambda: _FailingBackend()
    )
    response = client.post(
        "/support/contact",
        json=_enquiry_payload(message="A supply enquiry whose notification fails."),
    )
    assert response.status_code == 201, response.text
    reference = response.json()["ticket_number"]

    db = TestingSessionLocal()
    try:
        stored = (
            db.query(SupportTicket)
            .filter(SupportTicket.ticket_number == reference)
            .one_or_none()
        )
    finally:
        db.close()

    assert stored is not None
    assert stored.contact_email == "priya@shippingline.example"
    assert "Nair Ship Management" in stored.description


def test_a_too_short_message_is_rejected(mailbox):
    response = client.post("/support/contact", json=_enquiry_payload(message="hi"))
    assert response.status_code == 422
    assert mailbox.sent == []


# ---------------------------------------------------------------------------
# Database isolation
# ---------------------------------------------------------------------------

class TestDatabaseIsolation:
    """The module must run on a temporary database, never on the fixed file."""

    def test_engine_points_to_temporary_db_and_legacy_file_is_untouched(self):
        active_path = Path(engine.url.database).resolve()
        assert _TEMP_DB_PATH is not None, "_isolated_db did not bind a temporary database"
        assert active_path == _TEMP_DB_PATH, f"Engine uses {active_path}"
        assert active_path.name == TMP_DB_NAME
        assert active_path.exists()
        assert active_path != Path(LEGACY_DB_PATH).resolve()

        # The FastAPI dependency override must yield a session on that engine.
        override_fn = app.dependency_overrides.get(get_db)
        assert override_fn is not None, "FastAPI get_db override is missing"
        generator = override_fn()
        session = next(generator)
        try:
            assert session.bind.url == engine.url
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
