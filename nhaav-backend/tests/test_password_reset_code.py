"""The emailed-code password reset: request a code, then set a new password.

Covers the contract the login screen depends on:

  * requesting a code replies identically for a real and an unknown address and
    mails a random 6-digit code to the real one;
  * the code plus a new password actually changes the password and ends the
    old one;
  * a code works ONCE, is superseded by a newer request, and dies after its
    attempt budget — so a 6-digit secret cannot be brute forced.
"""
import hashlib
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app
from app.models.rate_limit_event import RateLimitEvent
from app.models.user import User, UserRole
from app.services.password_reset_code_service import PasswordResetCodeService
from app.utils.password import hash_password

engine = None
TestingSessionLocal = None

# Temporary database used by this module's isolation fixture.
TMP_DB_NAME = "test_password_reset_code_test.db"
_TEMP_DB_PATH = None

# Fixed database this module must never open or modify.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_password_reset_code.db",
)
LEGACY_DB_SHA256 = "259FEBC979D3AC51BBD9088F61D88A3190AE51837F845A5064A87BD2D60CC5CE"
LEGACY_DB_SIZE = 843776

EMAIL = "code_reset@example.com"
OLD_PASSWORD = "Password123!"
NEW_PASSWORD = "BrandNew123!"


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def _isolated_db(tmp_path_factory):
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    _MISSING = object()
    previous_engine = engine
    previous_session_local = TestingSessionLocal
    previous_override = app.dependency_overrides.get(get_db, _MISSING)

    temp_engine = None
    try:
        db_path = tmp_path_factory.mktemp("password_reset_code") / TMP_DB_NAME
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
    def __init__(self):
        self.sent = []

    def send(self, to_email, subject, body):
        self.sent.append({"to": to_email, "subject": subject, "body": body})
        return True


@pytest.fixture()
def mailbox(monkeypatch):
    backend = _RecordingBackend()
    monkeypatch.setattr(
        "app.services.email_service.get_email_backend", lambda: backend
    )
    return backend


@pytest.fixture()
def clean_limits():
    """Reset the auth budgets so one test's requests cannot 429 the next."""
    db = TestingSessionLocal()
    try:
        db.query(RateLimitEvent).delete()
        db.commit()
    finally:
        db.close()


def _seed_user(email: str = EMAIL, password: str = OLD_PASSWORD) -> None:
    db = TestingSessionLocal()
    try:
        if db.query(User).filter(User.email == email).first() is None:
            db.add(
                User(
                    email=email,
                    password_hash=hash_password(password),
                    role=UserRole.client,
                    full_name="Code Reset",
                    is_verified=True,
                )
            )
            db.commit()
    finally:
        db.close()


def _code_from(mailbox) -> str:
    body = mailbox.sent[-1]["body"]
    match = re.search(r"\b(\d{6})\b", body)
    assert match, f"no 6-digit code in the delivered email: {body!r}"
    return match.group(1)


def _request_code(email: str = EMAIL):
    return client.post("/auth/forgot-password/code", json={"email": email})


def _redeem(email: str, code: str, new_password: str = NEW_PASSWORD):
    return client.post(
        "/auth/reset-password/code",
        json={"email": email, "code": code, "new_password": new_password},
    )


def _login(email: str, password: str):
    return client.post("/auth/login", json={"email": email, "password": password})


def test_code_flow_changes_the_password(mailbox, clean_limits):
    _seed_user()

    asked = _request_code()
    assert asked.status_code == 200, asked.text
    assert asked.json()["code_ttl_minutes"] == PasswordResetCodeService.CODE_TTL_MINUTES
    assert len(mailbox.sent) == 1
    assert mailbox.sent[0]["to"] == EMAIL
    assert "reset code" in mailbox.sent[0]["subject"].lower()

    code = _code_from(mailbox)
    assert len(code) == 6

    reset = _redeem(EMAIL, code)
    assert reset.status_code == 200, reset.text

    # The new password works and the old one is gone.
    assert _login(EMAIL, NEW_PASSWORD).status_code == 200
    assert _login(EMAIL, OLD_PASSWORD).status_code == 401

    # Session-invalidating state is recorded, exactly like the link flow.
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == EMAIL).first()
        assert user.password_reset_at is not None
    finally:
        db.close()


def test_unknown_address_gets_the_same_answer_and_no_mail(mailbox, clean_limits):
    known = _request_code(EMAIL)
    assert known.status_code == 200, known.text
    mailbox.sent.clear()

    unknown = _request_code("nobody-here@example.com")
    assert unknown.status_code == 200, unknown.text
    assert unknown.json()["message"] == known.json()["message"]
    assert mailbox.sent == [], "no mail may go out for an address with no account"


def test_code_is_single_use(mailbox, clean_limits):
    _seed_user("single_use@example.com")
    _request_code("single_use@example.com")
    code = _code_from(mailbox)

    assert _redeem("single_use@example.com", code).status_code == 200
    second = _redeem("single_use@example.com", code, "Another123!")
    assert second.status_code == 400, second.text


def test_newer_code_supersedes_the_older_one(mailbox, clean_limits):
    _seed_user("supersede_code@example.com")
    _request_code("supersede_code@example.com")
    first = _code_from(mailbox)

    _request_code("supersede_code@example.com")
    second = _code_from(mailbox)

    stale = _redeem("supersede_code@example.com", first)
    assert stale.status_code == 400, "the superseded code must not work"

    fresh = _redeem("supersede_code@example.com", second)
    assert fresh.status_code == 200, fresh.text


def test_guess_budget_burns_the_code(mailbox, clean_limits):
    _seed_user("bruteforce@example.com")
    _request_code("bruteforce@example.com")
    real = _code_from(mailbox)
    wrong = "000000" if real != "000000" else "111111"

    for _ in range(PasswordResetCodeService.MAX_ATTEMPTS):
        assert _redeem("bruteforce@example.com", wrong).status_code == 400

    # The budget is spent, so even the REAL code is now refused.
    burnt = _redeem("bruteforce@example.com", real)
    assert burnt.status_code == 400, burnt.text
    assert _login("bruteforce@example.com", OLD_PASSWORD).status_code == 200


class TestDatabaseIsolation:
    """The password reset code test must use the temporary database, not the fixed file."""

    def test_engine_points_to_temporary_db_and_legacy_file_is_untouched(self):
        active_engine = engine
        active_path = Path(active_engine.url.database).resolve()

        assert _TEMP_DB_PATH is not None, "_isolated_db did not bind a temporary database"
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
