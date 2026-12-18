"""Regression tests for cookie sessions, CSRF, expiry, logout, refresh and devices.

Every test uses an isolated temporary SQLite database and synthetic accounts.
No real database, network, email or credential is used.
"""
import uuid
from datetime import datetime, timedelta

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.refresh_session import RefreshSession
from app.models.user import User, UserRole
from app.utils.password import hash_password

PASSWORD = "Password123!"
DEVICE_A = {"id": "device-a-111", "label": "Chrome on Windows"}
DEVICE_B = {"id": "device-b-222", "label": "Safari on iPhone"}
_MISSING = object()


@pytest.fixture
def isolated_db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'session_csrf.db'}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    previous = app.dependency_overrides.get(get_db, _MISSING)
    app.dependency_overrides[get_db] = override_get_db
    try:
        yield SessionLocal
    finally:
        if previous is _MISSING:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous
        engine.dispose()


def _create_user(
    SessionLocal,
    email: str,
    *,
    role: UserRole = UserRole.client,
    username: str | None = None,
) -> uuid.UUID:
    db = SessionLocal()
    try:
        user = User(
            email=email,
            username=username,
            password_hash=hash_password(PASSWORD),
            role=role,
            full_name="Synthetic Tester",
            is_verified=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id
    finally:
        db.close()


def _cookie_headers(response) -> dict:
    result = {}
    for header in response.headers.get_list("set-cookie"):
        parts = [part.strip() for part in header.split(";")]
        name, value = parts[0].split("=", 1)
        attrs = {}
        for part in parts[1:]:
            if "=" in part:
                key, val = part.split("=", 1)
                attrs[key.strip().lower()] = val.strip()
            else:
                attrs[part.strip().lower()] = True
        result[name] = (value, attrs)
    return result


def _login(client: TestClient, email: str, device: dict | None = None, force: bool = False):
    body = {"email": email, "password": PASSWORD}
    if device is not None:
        body["device_id"] = device["id"]
        body["device_label"] = device["label"]
        body["force_device_switch"] = force
    return client.post("/auth/login", json=body)


def _register(client: TestClient, email: str):
    return client.post(
        "/auth/register",
        json={
            "email": email,
            "password": PASSWORD,
            "role": "client",
            "full_name": "Synthetic Tester",
        },
    )


def _access_token_for(user_id: uuid.UUID, *, expires_delta: timedelta) -> str:
    now = datetime.utcnow()
    return jwt.encode(
        {
            "sub": str(user_id),
            "iat": now,
            "exp": now + expires_delta,
        },
        settings.JWT_SECRET,
        algorithm=settings.JWT_ALGORITHM,
    )


# --------------------------------------------------------------- cookie flags
def test_login_sets_secure_httponly_samesite_cookies_and_paths(
    isolated_db, monkeypatch
):
    _create_user(isolated_db, "cookie-secure@example.com")
    monkeypatch.setattr(settings, "COOKIE_SECURE", True)

    client = TestClient(app)
    resp = _login(client, "cookie-secure@example.com")
    assert resp.status_code == 200, resp.text

    cookies = _cookie_headers(resp)
    assert {"nhaav_access", "nhaav_refresh", "nhaav_csrf"} <= set(cookies)
    for name in ("nhaav_access", "nhaav_refresh", "nhaav_csrf"):
        assert "secure" in cookies[name][1], name
        assert cookies[name][1].get("samesite", "").lower() == "lax", name
    assert "httponly" in cookies["nhaav_access"][1]
    assert "httponly" in cookies["nhaav_refresh"][1]
    assert "httponly" not in cookies["nhaav_csrf"][1]
    assert cookies["nhaav_access"][1].get("path") == "/"
    assert cookies["nhaav_refresh"][1].get("path") == "/auth"
    assert cookies["nhaav_csrf"][1].get("path") == "/"


def test_local_http_cookies_omit_secure_but_keep_httponly_and_lax(
    isolated_db, monkeypatch
):
    _create_user(isolated_db, "cookie-local@example.com")
    monkeypatch.setattr(settings, "COOKIE_SECURE", False)

    client = TestClient(app)
    resp = _login(client, "cookie-local@example.com")
    assert resp.status_code == 200, resp.text

    cookies = _cookie_headers(resp)
    for name in ("nhaav_access", "nhaav_refresh", "nhaav_csrf"):
        assert "secure" not in cookies[name][1], name
        assert cookies[name][1].get("samesite", "").lower() == "lax", name
    assert "httponly" in cookies["nhaav_access"][1]
    assert "httponly" in cookies["nhaav_refresh"][1]
    assert "httponly" not in cookies["nhaav_csrf"][1]


# ------------------------------------------------------------------ admin CSRF
def test_admin_state_change_requires_matching_csrf_header(isolated_db):
    _create_user(
        isolated_db,
        "admin-csrf@example.com",
        role=UserRole.admin,
        username="csrf_admin",
    )
    client = TestClient(app)
    login = client.post(
        "/admin/auth/login",
        json={"username": "csrf_admin", "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    access_token = login.json()["access_token"]
    csrf = _cookie_headers(login)["nhaav_csrf"][0]

    assert client.post("/admin/auth/logout").status_code == 403
    assert (
        client.post(
            "/admin/auth/logout", headers={"X-CSRF-Token": "wrong-token"}
        ).status_code
        == 403
    )
    accepted = client.post("/admin/auth/logout", headers={"X-CSRF-Token": csrf})
    assert accepted.status_code == 200, accepted.text

    # Admin logout revokes the session id bound into the access token.
    assert (
        client.get(
            "/admin/auth/me", headers={"Authorization": f"Bearer {access_token}"}
        ).status_code
        == 401
    )


def test_csrf_rejection_covers_user_cookie_state_change(isolated_db):
    _create_user(isolated_db, "cookie-csrf@example.com")
    client = TestClient(app)
    login = _login(client, "cookie-csrf@example.com")
    assert login.status_code == 200, login.text
    csrf = _cookie_headers(login)["nhaav_csrf"][0]

    assert client.post("/auth/logout").status_code == 403
    assert (
        client.post("/auth/logout", headers={"X-CSRF-Token": "wrong"}).status_code
        == 403
    )
    assert client.post(
        "/auth/logout", headers={"X-CSRF-Token": csrf}
    ).status_code == 200


def test_bearer_requests_are_exempt_from_csrf(isolated_db):
    _create_user(isolated_db, "bearer-csrf@example.com")
    client = TestClient(app)
    login = _login(client, "bearer-csrf@example.com")
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]

    # The client still holds the session cookie, but the explicit Bearer token
    # wins and is not an ambient credential, so CSRF does not apply.
    resp = client.post(
        "/auth/logout", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200, resp.text


# ------------------------------------------------------------- session expiry
def test_expired_access_token_is_refused(isolated_db):
    user_id = _create_user(isolated_db, "expired-jwt@example.com")
    token = _access_token_for(user_id, expires_delta=timedelta(seconds=-5))
    client = TestClient(app)

    resp = client.get(
        "/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 401


def test_expired_refresh_session_is_refused(isolated_db):
    _create_user(isolated_db, "expired-refresh@example.com")
    client = TestClient(app)
    login = _login(client, "expired-refresh@example.com")
    assert login.status_code == 200, login.text
    refresh_token = login.json()["refresh_token"]

    db = isolated_db()
    try:
        row = db.query(RefreshSession).order_by(RefreshSession.issued_at.desc()).first()
        assert row is not None
        row.expires_at = datetime.utcnow() - timedelta(seconds=1)
        db.commit()
    finally:
        db.close()

    resp = TestClient(app).post(
        "/auth/refresh", json={"refresh_token": refresh_token}
    )
    assert resp.status_code == 401


def test_admin_access_token_stops_working_when_session_is_revoked(isolated_db):
    _create_user(
        isolated_db,
        "admin-expired@example.com",
        role=UserRole.admin,
        username="expired_admin",
    )
    client = TestClient(app)
    login = client.post(
        "/admin/auth/login",
        json={"username": "expired_admin", "password": PASSWORD},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]

    db = isolated_db()
    try:
        row = db.query(RefreshSession).order_by(RefreshSession.issued_at.desc()).first()
        assert row is not None
        row.revoked_at = datetime.utcnow()
        db.commit()
    finally:
        db.close()

    resp = client.get(
        "/admin/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 401


# --------------------------------------------------------------- logout flow
def test_logout_clears_cookies_and_revokes_refresh_token(isolated_db, monkeypatch):
    _create_user(isolated_db, "logout-cookies@example.com")
    monkeypatch.setattr(settings, "COOKIE_SECURE", True)
    # Secure cookies are only sent over HTTPS; emulate the deployed origin.
    client = TestClient(app, base_url="https://testserver")
    login = _login(client, "logout-cookies@example.com")
    assert login.status_code == 200, login.text
    refresh_token = login.json()["refresh_token"]
    csrf = _cookie_headers(login)["nhaav_csrf"][0]

    logout = client.post("/auth/logout", headers={"X-CSRF-Token": csrf})
    assert logout.status_code == 200, logout.text

    cleared = _cookie_headers(logout)
    for name, expected_path in (
        ("nhaav_access", "/"),
        ("nhaav_refresh", "/auth"),
        ("nhaav_csrf", "/"),
    ):
        assert name in cleared, name
        attrs = cleared[name][1]
        assert attrs.get("path") == expected_path, name
        assert attrs.get("samesite", "").lower() == "lax", name
        assert "secure" in attrs, name
        assert attrs.get("max-age") == "0" or "expires" in attrs, name
    assert "httponly" in cleared["nhaav_access"][1]
    assert "httponly" in cleared["nhaav_refresh"][1]

    revoked = TestClient(app).post(
        "/auth/refresh", json={"refresh_token": refresh_token}
    )
    assert revoked.status_code == 401


# -------------------------------------------------------------- refresh rules
def test_refresh_rotates_and_replay_revokes_all_sessions(isolated_db):
    _create_user(isolated_db, "refresh-replay@example.com")
    client = TestClient(app)
    login = _login(client, "refresh-replay@example.com")
    assert login.status_code == 200, login.text
    first_refresh = login.json()["refresh_token"]

    rotated = TestClient(app).post(
        "/auth/refresh", json={"refresh_token": first_refresh}
    )
    assert rotated.status_code == 200, rotated.text
    second_refresh = rotated.json()["refresh_token"]
    assert second_refresh and second_refresh != first_refresh

    replay = TestClient(app).post(
        "/auth/refresh", json={"refresh_token": first_refresh}
    )
    assert replay.status_code == 401

    # Reusing a consumed token is treated as theft: the successor is revoked too.
    after_replay = TestClient(app).post(
        "/auth/refresh", json={"refresh_token": second_refresh}
    )
    assert after_replay.status_code == 401


def test_refresh_accepts_the_httponly_cookie_for_auth_path(isolated_db):
    _create_user(isolated_db, "refresh-cookie@example.com")
    client = TestClient(app)
    login = _login(client, "refresh-cookie@example.com")
    assert login.status_code == 200, login.text
    original_refresh = _cookie_headers(login)["nhaav_refresh"][0]

    refreshed = client.post("/auth/refresh", json={})
    assert refreshed.status_code == 200, refreshed.text
    cookies = _cookie_headers(refreshed)
    assert {"nhaav_access", "nhaav_refresh", "nhaav_csrf"} <= set(cookies)
    assert cookies["nhaav_refresh"][0] != original_refresh
    assert cookies["nhaav_refresh"][1].get("path") == "/auth"

    # The rotated-away cookie can no longer be exchanged.
    stale = TestClient(app).post(
        "/auth/refresh", json={"refresh_token": original_refresh}
    )
    assert stale.status_code == 401


# ---------------------------------------------------------- device replacement
def test_cookie_session_device_replacement_refuses_old_device(isolated_db):
    user_id = _create_user(isolated_db, "device-cookie@example.com")
    device_a = TestClient(app)
    device_b = TestClient(app)

    first = _login(device_a, "device-cookie@example.com", DEVICE_A)
    assert first.status_code == 200, first.text
    assert device_a.get(
        "/auth/me", headers={"X-Device-Id": DEVICE_A["id"]}
    ).status_code == 200

    challenged = _login(device_b, "device-cookie@example.com", DEVICE_B)
    assert challenged.status_code == 409, challenged.text
    assert challenged.json()["detail"]["code"] == "device_conflict"

    switched = _login(
        device_b, "device-cookie@example.com", DEVICE_B, force=True
    )
    assert switched.status_code == 200, switched.text
    assert device_b.get(
        "/auth/me", headers={"X-Device-Id": DEVICE_B["id"]}
    ).status_code == 200

    displaced = device_a.get(
        "/auth/me", headers={"X-Device-Id": DEVICE_A["id"]}
    )
    assert displaced.status_code == 401
    assert "another device" in displaced.json()["detail"]

    db = isolated_db()
    try:
        user = db.query(User).filter(User.id == user_id).one()
        assert user.active_device_id == DEVICE_B["id"]
    finally:
        db.close()
