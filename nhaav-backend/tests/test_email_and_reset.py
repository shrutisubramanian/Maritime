"""
Regression tests for the production email/verification stack.

Pins the honest email contract introduced in the production-readiness pass:
  - registration/forgot-password/resend deliver real emails through the
    configured backend (console in dev, SMTP in production);
  - tokens appear ONLY in email bodies — never in logs/stdout;
  - password-reset tokens are SINGLE USE (iat-vs-password_reset_at guard);
  - production refuses to boot with console email or missing SMTP config.
"""
import hashlib
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
import jwt
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import Base, get_db
from app.config import Settings, settings
from app.models.rate_limit_event import RateLimitEvent
from app.models.user import User
from app.services.email_service import (
    ConsoleEmailBackend,
    EmailConfigurationError,
    EmailDeliveryError,
    SMTPEmailBackend,
)

# The fixed database file this module must never create or modify. Its parent
# is the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_email_reset.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check below.
LEGACY_DB_SHA256 = "44549C876664008F6692FAD3E2D6F7AA0E5F3EEA06895D897E9F71FEEA8C5FA6"
LEGACY_DB_SIZE = 843776
LEGACY_DB_MTIME = "2026-12-08 19:37:02"

# Engine, session factory and client are created fresh per test by the
# _fresh_db fixture below. Those module-level names are rebound before each
# test body runs, so the existing test code and helpers are unchanged.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
client = None  # type: ignore[assignment]


@pytest.fixture(autouse=True)
def _fresh_db(tmp_path):
    """Create a fully isolated SQLite database in tmp_path for every test.

    Lifecycle
    ---------
    1. A unique file path inside tmp_path is chosen -- never the fixed
       ``test_email_reset.db`` path.
    2. A fresh engine and session factory are bound to the module globals.
    3. FastAPI's get_db dependency is overridden to that session factory.
    4. The TestClient is created only after the override is live.
    5. Teardown always runs: the client is closed, the previous override is
       put back (or removed if there was none), module globals are cleared and
       the temporary engine is disposed.
    """
    _self = sys.modules[__name__]

    # 1. Temporary database path (never the fixed legacy path).
    db_path = tmp_path / "email_reset_test.db"
    assert os.path.abspath(str(db_path)) != os.path.abspath(LEGACY_DB_PATH), (
        "Fixture must not use the fixed legacy database path"
    )

    # Anything a previous fixture run installed is restored, not dropped.
    _had_override = get_db in app.dependency_overrides
    _previous_override = app.dependency_overrides.get(get_db)

    _engine = None
    _session_factory = None

    try:
        # 2. Fresh engine and session factory.
        _engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        _session_factory = sessionmaker(
            autocommit=False, autoflush=False, bind=_engine
        )

        # Schema in the temporary database only.
        Base.metadata.drop_all(bind=_engine)
        Base.metadata.create_all(bind=_engine)

        # Rebind module-level names used by the helpers and test bodies.
        _self.engine = _engine
        _self.TestingSessionLocal = _session_factory

        # 3. FastAPI dependency override: all app database access uses the
        # temporary session factory.
        def override_get_db():
            db = _session_factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db

        # 4. Build the client after the override is installed.
        _self.client = TestClient(app)

        yield
    finally:
        # 5. Nested try/finally: a client-close failure must not stop the
        # override restoration, global cleanup or engine disposal.
        try:
            if _self.client is not None:
                _self.client.close()
        finally:
            _self.client = None
            _self.TestingSessionLocal = None
            _self.engine = None

            if _had_override:
                app.dependency_overrides[get_db] = _previous_override
            else:
                app.dependency_overrides.pop(get_db, None)

            if _engine is not None:
                _engine.dispose()


@pytest.fixture(autouse=True)
def _clear_rate_limit_counters(_fresh_db):
    """
    Rate-limit counters are keyed by client IP, and every request in this module
    arrives from the same TestClient address. Without this, the module's own
    forgot-password calls exhaust the 5-per-window limit and the later tests
    observe 429s instead of the behaviour they assert. Clearing counters between
    tests is test isolation — no assertion is relaxed by it.

    Depends on _fresh_db explicitly so the cleanup always uses the temporary
    per-test database, never a fixed file.
    """
    db = TestingSessionLocal()
    try:
        db.query(RateLimitEvent).delete()
        db.commit()
    finally:
        db.close()
    yield


class RecordingBackend:
    """Captures sent emails in memory (test double for any real backend)."""

    def __init__(self):
        self.sent = []

    def send(self, to_email, subject, body):
        self.sent.append({"to": to_email, "subject": subject, "body": body})


@pytest.fixture()
def mailbox(monkeypatch):
    backend = RecordingBackend()
    monkeypatch.setattr(
        "app.services.email_service.get_email_backend", lambda: backend
    )
    return backend


def _extract_token(mailbox):
    """The token now travels ONLY inside the link — there is no bare code line."""
    import re

    body = mailbox.sent[-1]["body"]
    match = re.search(r"(?:verify_token|reset_token)=([^\s&\"']+)", body)
    assert match, f"no token in the delivered link: {body!r}"
    return match.group(1)


def _register(email, mailbox):
    resp = client.post(
        "/auth/register",
        json={
            "email": email,
            "password": "Password123!",
            "role": "client",
            "full_name": "Email User",
        },
    )
    assert resp.status_code == 201, resp.text


# ---------------------------------------------------------------------------
# 1. Registration + verification email
# ---------------------------------------------------------------------------

def test_registration_sends_verification_email(mailbox):
    _register("emailflow@example.com", mailbox)
    assert len(mailbox.sent) == 1
    mail = mailbox.sent[0]
    assert mail["to"] == "emailflow@example.com"
    assert "verify" in mail["subject"].lower()
    # The link is the only place the token appears; no bare code line.
    assert "verify_token=" in mail["body"]
    assert "token:" not in mail["body"]


def test_email_links_point_at_frontend_auth_pages(mailbox, monkeypatch):
    """
    Contract between the backend email composer and the frontend routes.

    The frontend redirects /login?verify_token=<t> -> /verify-email?token=<t>
    and /login?reset_token=<t> -> /reset-password?token=<t>; if these link
    shapes ever change, that redirect (and the reset page) silently breaks.
    """
    from app.services import email_service as es

    monkeypatch.setattr(es.settings, "FRONTEND_URL", "https://app.example.com")

    assert es.EmailService.send_verification_email("link@example.com", "VTOKEN")
    reset_ok = es.EmailService.send_password_reset_email("link@example.com", "RTOKEN")
    assert reset_ok

    verify_mail = mailbox.sent[-2]
    reset_mail = mailbox.sent[-1]
    assert "https://app.example.com/login?verify_token=VTOKEN" in verify_mail["body"]
    assert "https://app.example.com/login?reset_token=RTOKEN" in reset_mail["body"]


def test_registration_never_prints_token_to_logs(mailbox, capsys):
    _register("nolog@example.com", mailbox)
    captured = capsys.readouterr()
    token = _extract_token(mailbox)
    assert token not in captured.out
    assert token not in captured.err
    assert "[MOCK EMAIL]" not in captured.out
    assert "use token" not in captured.out


def test_verification_email_delivers_token_once(mailbox):
    _register("verifyonce@example.com", mailbox)
    token = _extract_token(mailbox)
    resp = client.post("/auth/verify-email", json={"token": token})
    assert resp.status_code == 200

    db = TestingSessionLocal()
    user = db.query(User).filter(User.email == "verifyonce@example.com").first()
    assert user is not None and user.is_verified is True
    db.close()


def test_resend_verification_sends_new_usable_token(mailbox):
    _register("resend@example.com", mailbox)
    assert len(mailbox.sent) == 1  # registration email

    resp = client.post(
        "/auth/resend-verification", json={"email": "resend@example.com"}
    )
    assert resp.status_code == 200
    assert len(mailbox.sent) == 2  # resend email

    new_token = _extract_token(mailbox)
    resp = client.post("/auth/verify-email", json={"token": new_token})
    assert resp.status_code == 200


def test_resend_verification_enumeration_safe(mailbox):
    before = len(mailbox.sent)
    resp = client.post(
        "/auth/resend-verification", json={"email": "ghost@example.com"}
    )
    assert resp.status_code == 200
    assert len(mailbox.sent) == before  # no email for unknown address


def test_expired_verification_token_fails():
    expired = jwt.encode(
        {
            "email": "emailflow@example.com",
            "type": "verify_email",
            "exp": datetime.utcnow() - timedelta(minutes=1),
        },
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )
    resp = client.post("/auth/verify-email", json={"token": expired})
    assert resp.status_code == 400


def test_email_delivery_failure_returns_503(mailbox, monkeypatch):
    def boom(*args, **kwargs):
        raise EmailDeliveryError("Email delivery failed")

    monkeypatch.setattr(
        "app.services.email_service.EmailService.send_verification_email", boom
    )
    resp = client.post(
        "/auth/register",
        json={
            "email": "smtpdown@example.com",
            "password": "Password123!",
            "role": "client",
            "full_name": "SMTP Down",
        },
    )
    assert resp.status_code == 503
    # The account itself was still created (retryable via resend).
    db = TestingSessionLocal()
    user = (
        db.query(User).filter(User.email == "smtpdown@example.com").first()
    )
    assert user is not None
    db.close()


def test_email_config_error_returns_503(mailbox, monkeypatch):
    def boom(*args, **kwargs):
        raise EmailConfigurationError("EMAIL_BACKEND=smtp requires: EMAIL_HOST")

    monkeypatch.setattr(
        "app.services.email_service.EmailService.send_verification_email", boom
    )
    resp = client.post(
        "/auth/register",
        json={
            "email": "misconfig@example.com",
            "password": "Password123!",
            "role": "client",
            "full_name": "Misconfig",
        },
    )
    assert resp.status_code == 503


# ---------------------------------------------------------------------------
# 2. Password reset flow
# ---------------------------------------------------------------------------

def test_forgot_password_sends_reset_email(mailbox):
    _register("reset1@example.com", mailbox)
    count = len(mailbox.sent)
    resp = client.post("/auth/forgot-password", json={"email": "reset1@example.com"})
    assert resp.status_code == 200
    assert len(mailbox.sent) == count + 1
    assert "reset" in mailbox.sent[-1]["subject"].lower()


def test_forgot_password_unknown_email_enumeration_safe(mailbox):
    count = len(mailbox.sent)
    resp = client.post("/auth/forgot-password", json={"email": "ghost2@example.com"})
    assert resp.status_code == 200
    assert len(mailbox.sent) == count


def test_forgot_password_never_prints_token(mailbox, capsys):
    _register("reset1@example.com", mailbox)
    client.post("/auth/forgot-password", json={"email": "reset1@example.com"})
    captured = capsys.readouterr()
    token = _extract_token(mailbox)
    assert token not in captured.out
    assert "[MOCK EMAIL]" not in captured.out


def test_reset_password_changes_password(mailbox):
    _register("resetflow@example.com", mailbox)
    client.post("/auth/forgot-password", json={"email": "resetflow@example.com"})
    token = _extract_token(mailbox)
    resp = client.post(
        "/auth/reset-password",
        json={"token": token, "new_password": "NewPassword123!"},
    )
    assert resp.status_code == 200
    login = client.post(
        "/auth/login",
        json={"email": "resetflow@example.com", "password": "NewPassword123!"},
    )
    assert login.status_code == 200


def test_reset_token_cannot_be_reused(mailbox):
    _register("reuse@example.com", mailbox)
    resp = client.post("/auth/forgot-password", json={"email": "reuse@example.com"})
    assert resp.status_code == 200
    token = _extract_token(mailbox)

    first = client.post(
        "/auth/reset-password", json={"token": token, "new_password": "Once123!"}
    )
    assert first.status_code == 200

    second = client.post(
        "/auth/reset-password", json={"token": token, "new_password": "Twice123!"}
    )
    assert second.status_code == 400

    # The first reset genuinely took effect and remains the valid password.
    login = client.post(
        "/auth/login", json={"email": "reuse@example.com", "password": "Once123!"}
    )
    assert login.status_code == 200


def test_new_reset_token_invalidates_old_one(mailbox):
    _register("supersede@example.com", mailbox)
    client.post("/auth/forgot-password", json={"email": "supersede@example.com"})
    old_token = _extract_token(mailbox)

    client.post("/auth/forgot-password", json={"email": "supersede@example.com"})
    new_token = _extract_token(mailbox)
    assert new_token != old_token

    use_new = client.post(
        "/auth/reset-password", json={"token": new_token, "new_password": "Latest123!"}
    )
    assert use_new.status_code == 200

    use_old = client.post(
        "/auth/reset-password", json={"token": old_token, "new_password": "Stale123!"}
    )
    assert use_old.status_code == 400


def test_expired_reset_token_fails(mailbox):
    _register("expiredreset@example.com", mailbox)
    expired = jwt.encode(
        {
            "email": "expiredreset@example.com",
            "type": "reset_password",
            "exp": datetime.utcnow() - timedelta(minutes=1),
        },
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )
    resp = client.post(
        "/auth/reset-password",
        json={"token": expired, "new_password": "Whatever123!"},
    )
    assert resp.status_code == 400


def test_reset_password_iat_not_after_last_reset(mailbox):
    """A token whose iat predates the last reset is rejected (single use)."""
    _register("iatskew@example.com", mailbox)
    db = TestingSessionLocal()
    user = db.query(User).filter(User.email == "iatskew@example.com").first()
    user.password_reset_at = datetime.now(timezone.utc) + timedelta(hours=1)
    db.commit()
    db.close()

    token = jwt.encode(
        {
            "email": "iatskew@example.com",
            "type": "reset_password",
            "iat": int(datetime.utcnow().timestamp()),
            "exp": datetime.utcnow() + timedelta(hours=1),
        },
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )
    resp = client.post(
        "/auth/reset-password", json={"token": token, "new_password": "Skew123!"}
    )
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# 3. Backends + production fail-fast
# ---------------------------------------------------------------------------

def test_console_backend_never_logs_body(caplog):
    backend = ConsoleEmailBackend()
    with caplog.at_level(logging.INFO, logger="nhaav.email"):
        backend.send("a@b.com", "Verify your Nhaav account", "token: SUPERSECRET")
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert "SUPERSECRET" not in logged
    assert "a@b.com" in logged
    assert "Verify your Nhaav account" in logged


def test_smtp_backend_requires_host_and_from():
    from app.services import email_service as es

    with patch(es.settings, "EMAIL_BACKEND", "smtp"), patch(
        es.settings, "EMAIL_HOST", ""
    ), patch(es.settings, "EMAIL_FROM", ""):
        with pytest.raises(es.EmailConfigurationError):
            es.get_email_backend()


def test_smtp_backend_built_when_configured():
    from app.services import email_service as es

    with patch(es.settings, "EMAIL_BACKEND", "smtp"), patch(
        es.settings, "EMAIL_HOST", "smtp.test.local"
    ), patch(es.settings, "EMAIL_FROM", "no-reply@test.local"), patch(
        es.settings, "EMAIL_HOST_USER", "user"
    ), patch(es.settings, "EMAIL_HOST_PASSWORD", "pass"):
        backend = es.get_email_backend()
        assert isinstance(backend, SMTPEmailBackend)
        assert backend.username == "user"


def test_production_rejects_console_backend(monkeypatch):
    # Settings() reads os.environ at construction — patch the environment,
    # not the singleton. The email check runs before the other production
    # fail-safes, so this error surfaces first.
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("EMAIL_BACKEND", "console")
    with pytest.raises(ValueError, match="EMAIL_BACKEND=console is forbidden"):
        Settings()


def test_production_requires_smtp_config(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("EMAIL_BACKEND", "smtp")
    monkeypatch.setenv("EMAIL_HOST", "")
    monkeypatch.delenv("EMAIL_FROM", raising=False)
    with pytest.raises(ValueError, match="EMAIL_HOST"):
        Settings()


def test_development_allows_console_backend(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("EMAIL_BACKEND", "console")
    s = Settings()  # must not raise
    assert s.EMAIL_BACKEND == "console"


# ------------------------------------------------- isolation safety check
def test_isolation_uses_tmp_path_never_legacy_db(tmp_path):
    """Prove the test infrastructure invariants hold for every test.

    1. The active engine points at a file inside pytest tmp_path, never at
       the fixed ``test_email_reset.db``.
    2. The fixed database file is untouched: it existed before this change,
       so its recorded SHA256, size and modification time must still match.
    3. The FastAPI dependency override resolves to the temporary factory.
    4. Each test starts with an empty database.
    """
    _self = sys.modules[__name__]

    # 1. Active engine URL must be under tmp_path, not the legacy path.
    active_url = str(_self.engine.url)
    assert os.path.abspath(
        active_url.removeprefix("sqlite:///")
    ) != os.path.abspath(LEGACY_DB_PATH), (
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

    # 3. The override must resolve to the temporary engine.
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


class patch:
    """Minimal attribute patch context manager (no mock import needed)."""

    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.original = None

    def __enter__(self):
        self.original = getattr(self.obj, self.name)
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, *exc):
        setattr(self.obj, self.name, self.original)
        return False
