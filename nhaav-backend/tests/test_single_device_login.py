"""ONE DEVICE PER LOGIN.

The rule: an account may use the platform from exactly one device at a time.
The device that logged in owns the session; a second device presenting the same
correct email/password is challenged with a 409 ``device_conflict`` and only
takes the session over if the human confirms ("switch devices?"). The displaced
device's requests are then refused with 401 — its JWT still decodes, but the
session no longer lives there.

Also pinned here:

  * switching devices does NOT consume an extra access pass (the live pass is
    transferred, its 6-hour clock keeps running)
  * logging out releases the device, so the next login from anywhere is
    unchallenged
  * a client that sends no device id at all keeps the previous behaviour
  * admins are platform staff and are never device-locked
  * optional authentication (public endpoints that enrich the response for a
    signed-in caller) treats a displaced device as ANONYMOUS rather than
    granting it the owner's privileges
"""
import hashlib
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from app.main import app
from app.database import Base, get_db
from app.middleware.auth_guard import get_optional_user
from app.models.support_ticket import SupportTicket
from app.models.user import User, UserRole
from app.services.access_token_service import AccessTokenService
from app.utils.password import hash_password
from entitlement_helpers import grant_marketplace_access

# The fixed database file this module must never read for tests or modify. Its
# parent is the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_single_device_login.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check below.
LEGACY_DB_SHA256 = "E0C9FE72351824DFF410D83E7029811ECFAA7D14A26141F6682A926C173B3718"
LEGACY_DB_SIZE = 851968
LEGACY_DB_MTIME = "2026-12-08 19:44:22"

# Engine, session factory and client are created fresh per test by the
# _fresh_db fixture below. Those module-level names are rebound before each test
# body runs, so the existing helpers and tests are unchanged.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
client = None  # type: ignore[assignment]

PASSWORD = "Password123!"
DEVICE_A = {"id": "device-aaa-111", "label": "Chrome on Windows"}
DEVICE_B = {"id": "device-bbb-222", "label": "Safari on iPhone"}


@pytest.fixture(autouse=True)
def _fresh_db(tmp_path):
    """Create a fully isolated SQLite database in tmp_path for every test.

    Lifecycle
    ---------
    1. A unique file path inside tmp_path is chosen -- never the fixed
       ``test_single_device_login.db`` path.
    2. A fresh engine and session factory are bound to the module globals, and
       the schema is created in the temporary database only.
    3. FastAPI's get_db dependency is overridden to that session factory.
    4. The TestClient is built after the override is live.
    5. Teardown always runs every stage: close the client, put back the
       previous override (or remove it), clear the module globals, dispose the
       temporary engine.
    """
    _self = sys.modules[__name__]

    # 1. Temporary database path (never the fixed legacy path).
    db_path = tmp_path / "single_device_login_test.db"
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

        # Rebind module-level names used by the helpers and test bodies.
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
        # 5. Every cleanup stage is nested so a failure in one does not skip
        # the next.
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


def _register(email: str) -> str:
    resp = client.post(
        "/auth/register",
        json={
            "email": email,
            "password": PASSWORD,
            "role": "client",
            "full_name": "Device Tester",
        },
    )
    assert resp.status_code == 201, resp.text
    return email


def _login(email: str, device: dict | None = None, force: bool = False) -> dict:
    body = {"email": email, "password": PASSWORD}
    if device is not None:
        body["device_id"] = device["id"]
        body["device_label"] = device["label"]
    if force:
        body["force_device_switch"] = True
    resp = client.post("/auth/login", json=body)
    return {"status": resp.status_code, "json": resp.json()}


def _token(email: str, device: dict | None = None) -> str:
    result = _login(email, device)
    assert result["status"] == 200, result
    return result["json"]["access_token"]


def _headers(token: str, device: dict | None = None) -> dict:
    headers = {"Authorization": f"Bearer {token}"}
    if device is not None:
        headers["X-Device-Id"] = device["id"]
    return headers


def _user(email: str) -> User:
    db = TestingSessionLocal()
    try:
        return db.query(User).filter(User.email == email).first()
    finally:
        db.close()


# --------------------------------------------------------------- happy path
def test_first_login_binds_the_device_and_the_same_device_is_never_challenged():
    email = _register("device_one@example.com")

    first = _login(email, DEVICE_A)
    assert first["status"] == 200, first
    assert first["json"]["device_session"]["label"] == DEVICE_A["label"]
    assert first["json"]["device_session"]["switched_from"] is None

    # The same device coming back (reload, second tab, refresh) owns the
    # session already — no challenge, and no second pass either.
    again = _login(email, DEVICE_A)
    assert again["status"] == 200, again
    assert again["json"]["device_session"]["switched_from"] is None
    assert _user(email).active_device_id == DEVICE_A["id"]


def test_second_device_is_challenged_then_takes_the_session_over():
    email = _register("device_two@example.com")
    _login(email, DEVICE_A)

    challenged = _login(email, DEVICE_B)
    assert challenged["status"] == 409, challenged
    detail = challenged["json"]["detail"]
    assert detail["code"] == "device_conflict"
    assert detail["active_device"]["label"] == DEVICE_A["label"]
    assert detail["requesting_device"]["label"] == DEVICE_B["label"]
    # The challenge changes nothing: the first device still owns the session.
    assert _user(email).active_device_id == DEVICE_A["id"]

    # The human confirms -> the retry with force_device_switch takes over.
    switched = _login(email, DEVICE_B, force=True)
    assert switched["status"] == 200, switched
    assert switched["json"]["device_session"]["switched_from"] == DEVICE_A["label"]
    assert _user(email).active_device_id == DEVICE_B["id"]

    # The displaced device is signed out on its very next request.
    stale = client.get(
        "/access/onboarding",
        headers=_headers(switched["json"]["access_token"], DEVICE_A),
    )
    assert stale.status_code == 401, stale.text
    assert "another device" in stale.json()["detail"]

    # ...and the new one works normally.
    live_token = switched["json"]["access_token"]
    assert (
        client.get("/access/onboarding", headers=_headers(live_token, DEVICE_B)).status_code
        == 200
    )


def test_switch_moves_the_live_session_without_burning_a_pass():
    """A paid pass is transferred to the new device; its 6-hour clock continues."""
    email = _register("device_pass@example.com")
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == email).first()
        grant_marketplace_access(db, user)
        AccessTokenService.provision_pack(db, user, token_count=10, source="test")
    finally:
        db.close()

    first = _login(email, DEVICE_A)
    assert first["status"] == 200, first
    session_before = first["json"]["access_session"]
    assert session_before is not None
    assert session_before["reused"] is False  # a pass was allocated

    switched = _login(email, DEVICE_B, force=True)
    assert switched["status"] == 200, switched
    session_after = switched["json"]["access_session"]
    # Same pass, same countdown: switching
    # devices is not a new session.
    assert session_after["expires_at"] == session_before["expires_at"]
    assert session_after["activated_at"] == session_before["activated_at"]
    assert session_after["reused"] is True

    balance = client.get(
        "/access/status",
        headers=_headers(switched["json"]["access_token"], DEVICE_B),
    ).json()
    assert balance["available_tokens"] == 9  # exactly one pass used, not two


def test_logout_releases_the_device_so_the_next_login_is_unchallenged():
    email = _register("device_logout@example.com")
    token = _token(email, DEVICE_A)

    logged_out = client.post("/auth/logout", headers=_headers(token, DEVICE_A))
    assert logged_out.status_code == 200, logged_out.text
    assert _user(email).active_device_id is None

    # Any device may sign in now — logging out IS the way to move deliberately.
    fresh = _login(email, DEVICE_B)
    assert fresh["status"] == 200, fresh


def test_a_displaced_device_cannot_mint_tokens_with_its_refresh_token():
    """The one-device rule must hold on the REFRESH path too.

    A JWT is refused on every request once the session moves, but its refresh
    token lives outside that check. If the displaced device could exchange it,
    it would keep minting fresh credentials — which then fail on protected
    routes, but should never be issued at all.
    """
    email = _register("device_refresh@example.com")
    laptop = _login(email, DEVICE_A)
    assert laptop["status"] == 200, laptop
    laptop_refresh = laptop["json"]["refresh_token"]
    assert laptop_refresh, "the suite exposes tokens in the body (EXPOSE_SESSION_TOKENS)"

    phone = _login(email, DEVICE_B, force=True)
    assert phone["status"] == 200, phone

    refused = client.post(
        "/auth/refresh",
        json={"refresh_token": laptop_refresh},
        headers={"X-Device-Id": DEVICE_A["id"]},
    )
    assert refused.status_code == 401, refused.text
    assert "another device" in refused.json()["detail"]

    # The device that owns the session is untouched: its own refresh still works.
    live = phone["json"]["refresh_token"]
    assert (
        client.post(
            "/auth/refresh",
            json={"refresh_token": live},
            headers={"X-Device-Id": DEVICE_B["id"]},
        ).status_code
        == 200
    )


def test_client_without_a_device_id_keeps_working_and_binds_nothing():
    email = _register("device_anon@example.com")

    assert _login(email)["status"] == 200
    assert _login(email)["status"] == 200  # no challenge, ever
    assert _user(email).active_device_id is None
    # A bound-less account is not restricted: an API client with a valid token
    # still reads its own state, device header or not.
    token = _token(email)
    assert client.get("/access/onboarding", headers=_headers(token)).status_code == 200


def test_admin_accounts_are_never_device_locked():
    db = TestingSessionLocal()
    try:
        admin = User(
            email="device_admin@nhaavmaritime.com",
            password_hash=hash_password("Admin@123"),
            role=UserRole.admin,
            full_name="Device Admin",
            is_verified=True,
        )
        db.add(admin)
        db.commit()
        admin_id = admin.id
    finally:
        db.close()

    for device in (DEVICE_A, DEVICE_B):
        resp = client.post(
            "/admin/auth/login",
            json={
                "email": "device_admin@nhaavmaritime.com",
                "password": "Admin@123",
                "device_id": device["id"],
                "device_label": device["label"],
            },
        )
        assert resp.status_code == 200, resp.text

    db = TestingSessionLocal()
    try:
        assert db.query(User).filter(User.id == admin_id).first().active_device_id is None
    finally:
        db.close()


# ------------------------------------------------- optional authentication
class _RecordingBackend:
    """Accepts support notifications without opening an SMTP connection."""

    def __init__(self):
        self.sent = []

    def send(self, to_email, subject, body):
        self.sent.append({"to": to_email, "subject": subject, "body": body})
        return True


def _support_ticket_owner(token: str, device: dict | None) -> uuid.UUID | None:
    """Who does OPTIONAL auth think we are when we raise a support ticket?

    ``POST /support/tickets`` is public and simply records the reporter's
    account when one is recognised, so the stored ``user_id`` is a direct
    read-out of whatever ``get_optional_user`` returned — without needing an
    endpoint that would 401.
    """
    resp = client.post(
        "/support/tickets",
        json={
            "name": "Device Tester",
            "email": "device.tester@example.com",
            "subject": "Optional auth identity probe",
            "message": "Which account does optional authentication resolve here?",
            "category": "technical",
        },
        headers=_headers(token, device),
    )
    # A displaced device is treated as anonymous, NOT refused: the page is public.
    assert resp.status_code == 201, resp.text
    db = TestingSessionLocal()
    try:
        ticket = (
            db.query(SupportTicket)
            .filter(SupportTicket.ticket_number == resp.json()["ticket_number"])
            .one()
        )
        return ticket.user_id
    finally:
        db.close()


def _optional_user_via_guard(token: str, device_id: str) -> uuid.UUID | None:
    """Ask the guard directly, for a caller that is not a browser endpoint."""
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(b"authorization", f"Bearer {token}".encode())],
        }
    )
    db = TestingSessionLocal()
    try:
        user = get_optional_user(request=request, token=token, db=db, device_id=device_id)
        return user.id if user is not None else None
    finally:
        db.close()


def test_optional_auth_treats_a_displaced_device_as_anonymous(monkeypatch):
    """A displaced device loses the user context; it does not get a 401.

    Optional authentication backs PUBLIC endpoints, so it cannot fail the
    request. The one-device rule is expressed as privilege loss: the displaced
    JWT still decodes, but ``get_optional_user`` returns ``None`` — the same
    answer an anonymous visitor gets — while the device that owns the session
    still resolves to the account. Accounts that never bound a device and
    admins are unaffected.
    """
    monkeypatch.setattr(
        "app.services.email_service.get_email_backend", lambda: _RecordingBackend()
    )

    email = _register("device_optional@example.com")
    laptop = _login(email, DEVICE_A)
    assert laptop["status"] == 200, laptop
    laptop_token = laptop["json"]["access_token"]
    account_id = _user(email).id

    # The owning device: optional auth recognises the account.
    assert _support_ticket_owner(laptop_token, DEVICE_A) == account_id

    phone = _login(email, DEVICE_B, force=True)
    assert phone["status"] == 200, phone
    phone_token = phone["json"]["access_token"]

    # The displaced device: same JWT, no user context, no error either.
    assert _support_ticket_owner(laptop_token, DEVICE_A) is None

    # The device that now owns the session is unaffected.
    assert _support_ticket_owner(phone_token, DEVICE_B) == account_id

    # No binding to begin with -> unchanged API-client behaviour.
    unbound_email = _register("device_optional_unbound@example.com")
    unbound_token = _token(unbound_email)
    assert _support_ticket_owner(unbound_token, DEVICE_B) == _user(unbound_email).id


def test_optional_auth_still_recognises_an_admin_from_any_device():
    """Admins are platform staff: the device rule never applies to them."""
    db = TestingSessionLocal()
    try:
        admin = User(
            email="device_optional_admin@nhaavmaritime.com",
            password_hash=hash_password("Admin@123"),
            role=UserRole.admin,
            full_name="Optional Auth Admin",
            is_verified=True,
        )
        db.add(admin)
        db.commit()
        admin_id = admin.id
    finally:
        db.close()

    login = client.post(
        "/admin/auth/login",
        json={
            "email": "device_optional_admin@nhaavmaritime.com",
            "password": "Admin@123",
            "device_id": DEVICE_A["id"],
            "device_label": DEVICE_A["label"],
        },
    )
    assert login.status_code == 200, login.text
    token = login.json().get("access_token")
    if not token:
        pytest.skip("admin login does not expose the token in this configuration")

    # A different device, and no device at all, both still resolve the admin.
    assert _optional_user_via_guard(token, DEVICE_B["id"]) == admin_id
    assert _optional_user_via_guard(token, "") == admin_id


# ------------------------------------------------- isolation safety check
def test_isolation_uses_tmp_path_never_legacy_db(tmp_path):
    """Prove the test infrastructure invariants hold for every test.

    1. The active engine points at a file inside pytest tmp_path, never at the
       fixed ``test_single_device_login.db``.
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
