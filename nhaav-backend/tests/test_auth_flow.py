# pyrefly: ignore [missing-import]
import hashlib
import os
import sys
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import Base, get_db
from app.models.user import User

# The fixed database file this module must never read for tests or modify. Its
# parent is the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_auth.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check below.
LEGACY_DB_SHA256 = "86B7F552CD1C22C09E562978444B7721917AF3D2EB847E2B5FE687A01A565D48"
LEGACY_DB_SIZE = 843776
LEGACY_DB_MTIME = "2026-12-08 19:35:56"

# Engine, session factory and client are created fresh per test by the
# _fresh_db fixture below. Those module-level names are rebound before each test
# body runs, so the existing test code is unchanged.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
client = None  # type: ignore[assignment]


@pytest.fixture(autouse=True)
def _fresh_db(tmp_path):
    """Create a fully isolated SQLite database in tmp_path for every test.

    Lifecycle
    ---------
    1. A unique file path inside tmp_path is chosen -- never the fixed
       ``test_auth.db`` path.
    2. A fresh engine and session factory are bound to the module globals.
    3. FastAPI's get_db dependency is overridden to that session factory.
    4. The TestClient is built after the override is live, then closed in
       teardown.
    5. Teardown always runs: the previous override is put back (or removed if
       there was none) and the temporary engine is disposed.
    """
    _self = sys.modules[__name__]

    # 1. Temporary database path (never the fixed legacy path).
    db_path = tmp_path / "auth_flow_test.db"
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

        # Schema in the temporary database only.
        Base.metadata.drop_all(bind=_engine)
        Base.metadata.create_all(bind=_engine)

        # Rebind module-level names used by the test body.
        _self.engine = _engine
        _self.TestingSessionLocal = _session_factory

        # 3. FastAPI dependency override: all app database access uses the
        # temporary session factory.
        def _override_get_db():
            db = _session_factory()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _override_get_db

        # 4. Client only after the override is installed.
        _client = TestClient(app)
        _self.client = _client

        yield
    finally:
        # 5. Close the client, restore the override, clear refs, dispose engine.
        # Each stage is nested so a failure in one does not skip the next.
        try:
            if _client is not None:
                _client.close()
        finally:
            try:
                if _had_override:
                    app.dependency_overrides[get_db] = _previous_override
                else:
                    app.dependency_overrides.pop(get_db, None)
            finally:
                try:
                    _self.client = None
                    _self.TestingSessionLocal = None
                    _self.engine = None
                finally:
                    if _engine is not None:
                        _engine.dispose()


class _RecordingBackend:
    """Captures rendered messages instead of sending them."""

    def __init__(self):
        self.sent = []

    def send(self, to_email, subject, body):
        self.sent.append({"to": to_email, "subject": subject, "body": body})


@pytest.fixture()
def mailbox(monkeypatch):
    """
    Route delivery into an in-memory mailbox.

    Registration and forgot-password used to print the token to stdout, which
    is exactly what the production email contract forbids (see
    test_email_and_reset.py, which asserts no token reaches stdout). The token
    is taken from the delivered message body instead.
    """
    backend = _RecordingBackend()
    monkeypatch.setattr(
        "app.services.email_service.get_email_backend", lambda: backend
    )
    return backend


def _token_from_last_message(mailbox):
    """
    The token is carried inside the delivered link (and nowhere else) — the
    email no longer prints a bare code line.
    """
    import re

    body = mailbox.sent[-1]["body"]
    match = re.search(r"(?:verify_token|reset_token)=([^\s&\"']+)", body)
    assert match, f"no token in the delivered link: {body!r}"
    return match.group(1)


def test_full_auth_flow(mailbox):
    # 1. Register a new user
    user_data = {
        "email": "test_auth@example.com",
        "password": "Password123!",
        "role": "client",
        "full_name": "Test User",
        "phone": "1234567890"
    }

    response = client.post("/auth/register", json=user_data)
    assert response.status_code == 201, response.text
    assert response.json()["email"] == "test_auth@example.com"
    assert response.json()["is_verified"] == False

    # The verification link is delivered by email, never logged.
    verify_token = _token_from_last_message(mailbox)

    # 2. Verify Email
    verify_response = client.post("/auth/verify-email", json={"token": verify_token})
    assert verify_response.status_code == 200

    # 3. Login
    login_data = {
        "email": "test_auth@example.com",
        "password": "Password123!"
    }
    login_response = client.post("/auth/login", json=login_data)
    assert login_response.status_code == 200
    tokens = login_response.json()
    assert "access_token" in tokens
    assert "refresh_token" in tokens

    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]

    # 4. Access protected route (me)
    me_response = client.get("/auth/me", headers={"Authorization": f"Bearer {access_token}"})
    assert me_response.status_code == 200
    assert me_response.json()["is_verified"] == True

    # 5. Refresh token
    refresh_response = client.post("/auth/refresh", json={"refresh_token": refresh_token})
    assert refresh_response.status_code == 200
    new_tokens = refresh_response.json()
    assert "access_token" in new_tokens
    assert new_tokens["access_token"] != access_token

    # 6. Forgot Password
    forgot_response = client.post("/auth/forgot-password", json={"email": "test_auth@example.com"})
    assert forgot_response.status_code == 200
    reset_token = _token_from_last_message(mailbox)

    # 7. Reset Password
    reset_data = {
        "token": reset_token,
        "new_password": "NewPassword123!"
    }
    reset_response = client.post("/auth/reset-password", json=reset_data)
    assert reset_response.status_code == 200

    # 8. Login with new password
    new_login_data = {
        "email": "test_auth@example.com",
        "password": "NewPassword123!"
    }
    new_login_response = client.post("/auth/login", json=new_login_data)
    assert new_login_response.status_code == 200


# ------------------------------------------------- isolation safety check
def test_isolation_uses_tmp_path_never_legacy_db(tmp_path):
    """Prove the test infrastructure invariants hold for every test.

    1. The active engine points at a file inside pytest tmp_path, never at the
       fixed ``test_auth.db``.
    2. The fixed database file is untouched: it existed before this change, so
       its recorded SHA256, size and modification time must still match.
    3. The FastAPI dependency override resolves to the temporary factory.
    4. Each test starts with an empty database.
    """
    _self = sys.modules[__name__]

    # 1. Active engine URL must be under tmp_path, not the legacy path.
    active_url = str(_self.engine.url)
    _db_file = Path(active_url.removeprefix("sqlite:///")).resolve()
    assert os.path.abspath(str(_db_file)) != os.path.abspath(LEGACY_DB_PATH), (
        f"Engine is using the fixed legacy path: {active_url}"
    )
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
