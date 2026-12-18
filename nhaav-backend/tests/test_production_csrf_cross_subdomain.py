"""Production cross-subdomain CSRF and session regression tests.

Architecture under test:
  frontend https://nhaav.com  ->  backend https://api.nhaav.com

Auth cookies stay host-only on the API host and Secure. The readable-by-JS
cookie cannot be seen by `document.cookie` on the frontend host, so the CSRF
token is delivered by authenticated API responses and `GET /auth/csrf` with
strict Origin controls.

All tests are local, in-process and use a temporary SQLite database. No network
or production connection is made.
"""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.user import User, UserRole
from app.utils.password import hash_password

PASSWORD = "Password123!"
FRONTEND_ORIGIN = "https://nhaav.com"
API_BASE = "https://api.nhaav.com"
_MISSING = object()


@pytest.fixture
def isolated_db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'cross_subdomain.db'}",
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


def _create_user(SessionLocal, email, *, role=UserRole.client, username=None):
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


def _cookie_headers(response):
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


def _client(monkeypatch, *, frontend_origin=FRONTEND_ORIGIN):
    monkeypatch.setattr(settings, "CORS_ORIGINS", [frontend_origin])
    monkeypatch.setattr(settings, "COOKIE_SECURE", True)
    return TestClient(app, base_url=API_BASE)


def _login(client, email, origin=FRONTEND_ORIGIN, device_id=None):
    body = {"email": email, "password": PASSWORD}
    headers = {"Origin": origin}
    if device_id:
        body["device_id"] = device_id
        body["device_label"] = "Chrome on Windows"
        headers["X-Device-Id"] = device_id
    return client.post("/auth/login", json=body, headers=headers)


def _csrf_from_cookie(client):
    return client.cookies.get("nhaav_csrf")


# ------------------------------------------------- root cause / cookie shape
def test_auth_and_csrf_cookies_are_host_only_secure_and_not_domain_scoped(
    isolated_db, monkeypatch
):
    _create_user(isolated_db, "host-only@example.com")
    client = _client(monkeypatch)
    login = _login(client, "host-only@example.com")
    assert login.status_code == 200, login.text

    cookies = _cookie_headers(login)
    assert {"nhaav_access", "nhaav_refresh", "nhaav_csrf"} <= set(cookies)
    for name, (_, attrs) in cookies.items():
        assert "domain" not in attrs, f"{name} must stay host-only (no Domain)"
        assert "secure" in attrs, f"{name} must be Secure in production"
        assert attrs.get("samesite", "").lower() == "lax"
    assert "httponly" in cookies["nhaav_access"][1]
    assert "httponly" in cookies["nhaav_refresh"][1]

    # The CSRF token the frontend can use is returned in the authenticated
    # body; it equals the server-side double-submit cookie.
    body = login.json()
    assert body["csrf_token"] == cookies["nhaav_csrf"][0]


def test_login_never_exposes_jwts_but_still_delivers_csrf_when_tokens_hidden(
    isolated_db, monkeypatch
):
    _create_user(isolated_db, "no-jwt@example.com")
    client = _client(monkeypatch)
    monkeypatch.setattr(settings, "EXPOSE_SESSION_TOKENS", False)

    login = _login(client, "no-jwt@example.com")
    assert login.status_code == 200, login.text
    body = login.json()
    assert body.get("access_token") is None
    assert body.get("refresh_token") is None
    assert body["csrf_token"] == _cookie_headers(login)["nhaav_csrf"][0]


# --------------------------------------------------- dedicated token endpoint
def test_csrf_endpoint_returns_current_token_after_page_reload(
    isolated_db, monkeypatch
):
    _create_user(isolated_db, "reload@example.com")
    client = _client(monkeypatch)
    login = _login(client, "reload@example.com")
    assert login.status_code == 200, login.text
    token = login.json()["csrf_token"]

    # A reload loses JS memory; the cookie remains. The endpoint restores the
    # same token without rotating it for other tabs.
    fetched = client.get("/auth/csrf", headers={"Origin": FRONTEND_ORIGIN})
    assert fetched.status_code == 200, fetched.text
    assert fetched.json() == {"csrf_token": token}

    logout = client.post(
        "/auth/logout",
        headers={"Origin": FRONTEND_ORIGIN, "X-CSRF-Token": token},
    )
    assert logout.status_code == 200, logout.text


def test_csrf_endpoint_requires_authentication(isolated_db, monkeypatch):
    _client(monkeypatch)
    anonymous = TestClient(app, base_url=API_BASE)
    resp = anonymous.get("/auth/csrf", headers={"Origin": FRONTEND_ORIGIN})
    assert resp.status_code == 401


def test_csrf_endpoint_rejects_allowed_and_foreign_origins(isolated_db, monkeypatch):
    _create_user(isolated_db, "origin@example.com")
    client = _client(monkeypatch)
    assert _login(client, "origin@example.com").status_code == 200

    allowed = client.get("/auth/csrf", headers={"Origin": FRONTEND_ORIGIN})
    assert allowed.status_code == 200, allowed.text

    evil = client.get("/auth/csrf", headers={"Origin": "https://evil.example.com"})
    assert evil.status_code == 403

    evil_referer = client.get(
        "/auth/csrf",
        headers={"Referer": "https://evil.example.com/page"},
    )
    assert evil_referer.status_code == 403

    cross_site = client.get("/auth/csrf", headers={"Sec-Fetch-Site": "cross-site"})
    assert cross_site.status_code == 403

    same_site = client.get(
        "/auth/csrf", headers={"Sec-Fetch-Site": "same-site"}
    )
    assert same_site.status_code == 200


def test_csrf_endpoint_repairs_a_missing_token_cookie_without_rotating(
    isolated_db, monkeypatch
):
    _create_user(isolated_db, "repair@example.com")
    client = _client(monkeypatch)
    login = _login(client, "repair@example.com")
    assert login.status_code == 200, login.text
    access_value = _cookie_headers(login)["nhaav_access"][0]

    # Keep only the access cookie to emulate a missing CSRF cookie.
    fresh = TestClient(app, base_url=API_BASE)
    fresh.cookies.set("nhaav_access", access_value)
    resp = fresh.get("/auth/csrf", headers={"Origin": FRONTEND_ORIGIN})
    assert resp.status_code == 200, resp.text
    new_token = resp.json()["csrf_token"]
    assert new_token
    assert _cookie_headers(resp)["nhaav_csrf"][0] == new_token

    logout = fresh.post(
        "/auth/logout",
        headers={"Origin": FRONTEND_ORIGIN, "X-CSRF-Token": new_token},
    )
    assert logout.status_code == 200, logout.text


# ------------------------------------------------- user/admin CSRF behaviour
def test_user_writes_reject_missing_and_mismatched_csrf_and_accept_valid(
    isolated_db, monkeypatch
):
    _create_user(isolated_db, "user-csrf@example.com")
    client = _client(monkeypatch)
    login = _login(client, "user-csrf@example.com")
    token = login.json()["csrf_token"]

    assert client.post("/auth/logout", headers={"Origin": FRONTEND_ORIGIN}).status_code == 403
    assert (
        client.post(
            "/auth/logout",
            headers={"Origin": FRONTEND_ORIGIN, "X-CSRF-Token": "not-the-token"},
        ).status_code
        == 403
    )
    ok = client.post(
        "/auth/logout",
        headers={"Origin": FRONTEND_ORIGIN, "X-CSRF-Token": token},
    )
    assert ok.status_code == 200, ok.text


def test_admin_login_returns_csrf_token_and_admin_writes_are_protected(
    isolated_db, monkeypatch
):
    _create_user(
        isolated_db,
        "cross-admin@example.com",
        role=UserRole.admin,
        username="cross_admin",
    )
    client = _client(monkeypatch)
    login = client.post(
        "/admin/auth/login",
        json={"username": "cross_admin", "password": PASSWORD},
        headers={"Origin": FRONTEND_ORIGIN},
    )
    assert login.status_code == 200, login.text
    body = login.json()
    assert body["csrf_token"] == _cookie_headers(login)["nhaav_csrf"][0]

    assert client.get("/auth/csrf", headers={"Origin": FRONTEND_ORIGIN}).status_code == 200
    assert (
        client.post("/admin/auth/logout", headers={"Origin": FRONTEND_ORIGIN}).status_code
        == 403
    )
    assert (
        client.post(
            "/admin/auth/logout",
            headers={"Origin": FRONTEND_ORIGIN, "X-CSRF-Token": "wrong"},
        ).status_code
        == 403
    )
    accepted = client.post(
        "/admin/auth/logout",
        headers={"Origin": FRONTEND_ORIGIN, "X-CSRF-Token": body["csrf_token"]},
    )
    assert accepted.status_code == 200, accepted.text


# -------------------------------------------- refresh rotation / multi-tab
def test_refresh_rotates_csrf_and_stale_tab_token_is_repaired(isolated_db, monkeypatch):
    _create_user(isolated_db, "rotate@example.com")
    client = _client(monkeypatch)
    login = _login(client, "rotate@example.com")
    assert login.status_code == 200, login.text
    old_token = login.json()["csrf_token"]
    old_refresh = login.json()["refresh_token"]

    refreshed = client.post(
        "/auth/refresh",
        json={},
        headers={"Origin": FRONTEND_ORIGIN},
    )
    assert refreshed.status_code == 200, refreshed.text
    new_token = refreshed.json()["csrf_token"]
    assert new_token and new_token != old_token
    assert _cookie_headers(refreshed)["nhaav_csrf"][0] == new_token
    assert refreshed.json()["refresh_token"] != old_refresh

    # Another open tab still holds the old in-memory CSRF token. Its write is
    # rejected, then GET /auth/csrf returns the current token and the retry works.
    stale = client.post(
        "/auth/logout",
        headers={"Origin": FRONTEND_ORIGIN, "X-CSRF-Token": old_token},
    )
    assert stale.status_code == 403
    repaired = client.get("/auth/csrf", headers={"Origin": FRONTEND_ORIGIN})
    assert repaired.status_code == 200
    assert repaired.json()["csrf_token"] == new_token
    logout = client.post(
        "/auth/logout",
        headers={"Origin": FRONTEND_ORIGIN, "X-CSRF-Token": repaired.json()["csrf_token"]},
    )
    assert logout.status_code == 200, logout.text


def test_two_tabs_share_one_cookie_token_and_rotation_stales_other_tab(
    isolated_db, monkeypatch
):
    _create_user(isolated_db, "tabs@example.com")
    tab_a = _client(monkeypatch)
    login = _login(tab_a, "tabs@example.com")
    assert login.status_code == 200, login.text
    token_a = login.json()["csrf_token"]
    access = _cookie_headers(login)["nhaav_access"][0]
    refresh = _cookie_headers(login)["nhaav_refresh"][0]
    old_csrf_cookie = _cookie_headers(login)["nhaav_csrf"][0]

    tab_b = TestClient(app, base_url=API_BASE)
    tab_b.cookies.set("nhaav_access", access)
    tab_b.cookies.set("nhaav_refresh", refresh, path="/auth")
    tab_b.cookies.set("nhaav_csrf", old_csrf_cookie)
    assert tab_b.get("/auth/csrf", headers={"Origin": FRONTEND_ORIGIN}).json()[
        "csrf_token"
    ] == token_a

    # Tab A rotates the cookies (shared browser jar). Tab B has the new cookie
    # but its JS memory still has token_a.
    rotated = tab_a.post("/auth/refresh", json={}, headers={"Origin": FRONTEND_ORIGIN})
    assert rotated.status_code == 200, rotated.text
    new_csrf_cookie = _cookie_headers(rotated)["nhaav_csrf"][0]
    new_access = _cookie_headers(rotated)["nhaav_access"][0]
    tab_b.cookies.set("nhaav_access", new_access)
    tab_b.cookies.set("nhaav_csrf", new_csrf_cookie)

    stale = tab_b.post(
        "/auth/logout",
        headers={"Origin": FRONTEND_ORIGIN, "X-CSRF-Token": token_a},
    )
    assert stale.status_code == 403
    repaired = tab_b.get("/auth/csrf", headers={"Origin": FRONTEND_ORIGIN})
    assert repaired.json()["csrf_token"] == new_csrf_cookie
    ok = tab_b.post(
        "/auth/logout",
        headers={"Origin": FRONTEND_ORIGIN, "X-CSRF-Token": new_csrf_cookie},
    )
    assert ok.status_code == 200, ok.text


# ----------------------------------------------------- upload compatibility
def test_document_upload_passes_csrf_with_cookie_session(isolated_db, monkeypatch):
    _create_user(isolated_db, "upload@example.com")
    client = _client(monkeypatch)
    login = _login(client, "upload@example.com")
    token = login.json()["csrf_token"]

    missing = client.post(
        "/documents/upload",
        headers={"Origin": FRONTEND_ORIGIN},
    )
    assert missing.status_code == 403

    # With the valid CSRF header the request reaches route validation (missing
    # multipart fields -> 422) instead of being blocked by CSRF.
    allowed = client.post(
        "/documents/upload",
        headers={"Origin": FRONTEND_ORIGIN, "X-CSRF-Token": token},
    )
    assert allowed.status_code != 403
    assert allowed.status_code in (401, 422), allowed.text


# ---------------------------------------------------------- CORS credentials
def test_credentialed_cors_allows_configured_origin_and_not_foreign(
    monkeypatch
):
    allowed_origin = "http://localhost:3000"
    client = TestClient(app, base_url="http://localhost:8000")

    preflight = client.options(
        "/auth/logout",
        headers={
            "Origin": allowed_origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-csrf-token,x-device-id",
        },
    )
    assert preflight.status_code in (200, 204)
    assert preflight.headers.get("access-control-allow-origin") == allowed_origin
    assert preflight.headers.get("access-control-allow-credentials") == "true"
    assert "x-csrf-token" in preflight.headers.get("access-control-allow-headers", "").lower()

    foreign = client.options(
        "/auth/logout",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "x-csrf-token",
        },
    )
    assert "access-control-allow-origin" not in foreign.headers
    assert "access-control-allow-origin" not in (foreign.headers.get("access-control-allow-origin") or "")


def test_frontend_no_longer_reads_csrf_cookie_or_stores_auth_tokens():
    import pathlib

    import re

    def code_only(text: str) -> str:
        text = re.sub(r"/\*[\s\S]*?\*/", "", text)
        return re.sub(r"//.*", "", text)

    root = pathlib.Path(__file__).resolve().parents[2] / "nhaav-frontend" / "src" / "services"
    api_env = code_only((root / "apiEnv.ts").read_text(encoding="utf-8"))
    csrf = code_only((root / "csrf.ts").read_text(encoding="utf-8"))
    assert "document.cookie" not in api_env
    assert "document.cookie" not in csrf
    assert "localStorage" not in csrf
    assert "sessionStorage" not in csrf
    assert "/auth/csrf" in csrf
    assert "Authorization" not in csrf
