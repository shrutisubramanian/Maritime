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
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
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

SQLALCHEMY_DATABASE_URL = "sqlite:///./test_single_device_login.db"
engine = create_engine(
    SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

PASSWORD = "Password123!"
DEVICE_A = {"id": "device-aaa-111", "label": "Chrome on Windows"}
DEVICE_B = {"id": "device-bbb-222", "label": "Safari on iPhone"}


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    yield
    Base.metadata.drop_all(bind=engine)
    if previous is None:
        app.dependency_overrides.pop(get_db, None)
    else:
        app.dependency_overrides[get_db] = previous


client = TestClient(app)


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
