"""Focused regression tests for authentication response cache headers.

Every successful and failed response under /auth and /admin/auth must carry
`Cache-Control: no-store`, while unrelated/public endpoints keep their normal
caching behavior. The tests use an isolated temporary SQLite database and
synthetic accounts only.
"""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app
from app.models.user import User, UserRole
from app.utils.password import hash_password

PASSWORD = "Password123!"
FRONTEND_ORIGIN = "https://nhaav.test"
_MISSING = object()


@pytest.fixture
def isolated_db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'auth_cache_headers.db'}",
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
            full_name="Synthetic Cache Tester",
            is_verified=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id
    finally:
        db.close()


def _assert_no_store(response, expected_status):
    assert response.status_code == expected_status, response.text
    assert response.headers.get("cache-control") == "no-store", response.headers


def _assert_security_headers(response):
    assert response.headers.get("x-content-type-options") == "nosniff"
    assert response.headers.get("x-frame-options") == "DENY"
    assert response.headers.get("referrer-policy") == "no-referrer"
    assert response.headers.get("cross-origin-opener-policy") == "same-origin"
    assert response.headers.get("permissions-policy") == "geolocation=(), microphone=(), camera=()"


def _login(client, email, password=PASSWORD):
    return client.post("/auth/login", json={"email": email, "password": password})


# --------------------------------------------------------------- user login
def test_user_login_success_failure_and_validation_are_no_store(isolated_db):
    email = f"cache-login-{uuid.uuid4().hex[:8]}@example.com"
    _create_user(isolated_db, email)
    client = TestClient(app)

    success = _login(client, email)
    _assert_no_store(success, 200)
    _assert_security_headers(success)
    assert success.headers.get("set-cookie")
    assert "nhaav_access" in success.cookies
    assert "nhaav_refresh" in success.cookies
    assert "nhaav_csrf" in success.cookies

    wrong_password = _login(client, email, "WrongPassword123!")
    _assert_no_store(wrong_password, 401)
    _assert_security_headers(wrong_password)

    invalid_payload = client.post("/auth/login", json={"email": email})
    _assert_no_store(invalid_payload, 422)


# ------------------------------------------------- me / csrf / refresh / logout
def test_me_csrf_refresh_and_logout_success_and_errors_are_no_store(isolated_db):
    email = f"cache-session-{uuid.uuid4().hex[:8]}@example.com"
    _create_user(isolated_db, email)
    client = TestClient(app)

    login = _login(client, email)
    _assert_no_store(login, 200)
    csrf = login.json()["csrf_token"]

    me = client.get("/auth/me")
    _assert_no_store(me, 200)

    csrf_ok = client.get("/auth/csrf")
    _assert_no_store(csrf_ok, 200)
    assert csrf_ok.json()["csrf_token"] == csrf

    csrf_foreign = client.get(
        "/auth/csrf", headers={"Origin": "https://evil.example.com"}
    )
    _assert_no_store(csrf_foreign, 403)

    refresh = client.post("/auth/refresh", json={})
    _assert_no_store(refresh, 200)
    rotated_csrf = refresh.json()["csrf_token"]

    logout_without_csrf = client.post("/auth/logout")
    _assert_no_store(logout_without_csrf, 403)

    logout = client.post(
        "/auth/logout",
        headers={"X-CSRF-Token": rotated_csrf},
    )
    _assert_no_store(logout, 200)

    me_after_logout = client.get("/auth/me")
    _assert_no_store(me_after_logout, 401)

    refresh_after_logout = client.post("/auth/refresh", json={})
    _assert_no_store(refresh_after_logout, 401)

    anonymous = TestClient(app)
    anonymous_csrf = anonymous.get("/auth/csrf")
    _assert_no_store(anonymous_csrf, 401)

    anonymous_login = anonymous.post(
        "/auth/login",
        json={"email": email, "password": PASSWORD},
    )
    # Re-login after the rate-limit counters from earlier unique calls still
    # returns a normal auth response shape, with the same no-store policy.
    _assert_no_store(anonymous_login, 200)


# ------------------------------------- registration / password reset / verify
def test_registration_and_password_reset_and_verification_are_no_store(isolated_db):
    email = f"cache-reset-{uuid.uuid4().hex[:8]}@example.com"
    client = TestClient(app)

    register = client.post(
        "/auth/register",
        json={
            "email": email,
            "password": PASSWORD,
            "role": "client",
            "full_name": "Synthetic Cache Tester",
            "designation": "Ship Owner",
        },
    )
    _assert_no_store(register, 201)

    forgot = client.post("/auth/forgot-password", json={"email": email})
    _assert_no_store(forgot, 200)

    forgot_code = client.post("/auth/forgot-password/code", json={"email": email})
    _assert_no_store(forgot_code, 200)

    reset = client.post(
        "/auth/reset-password",
        json={"token": "invalid-token", "new_password": PASSWORD},
    )
    _assert_no_store(reset, 400)

    reset_code = client.post(
        "/auth/reset-password/code",
        json={"email": email, "code": "000000", "new_password": PASSWORD},
    )
    _assert_no_store(reset_code, 400)

    verify = client.post("/auth/verify-email", json={"token": "invalid-token"})
    _assert_no_store(verify, 400)

    resend = client.post("/auth/resend-verification", json={"email": email})
    _assert_no_store(resend, 200)


# --------------------------------------------------------------- admin auth
def test_admin_auth_success_and_error_responses_are_no_store(isolated_db):
    email = f"cache-admin-{uuid.uuid4().hex[:8]}@example.com"
    username = f"cache_admin_{uuid.uuid4().hex[:8]}"
    _create_user(isolated_db, email, role=UserRole.admin, username=username)
    client = TestClient(app)

    login = client.post(
        "/admin/auth/login",
        json={"username": username, "password": PASSWORD},
    )
    _assert_no_store(login, 200)
    _assert_security_headers(login)
    csrf = login.json()["csrf_token"]

    wrong = client.post(
        "/admin/auth/login",
        json={"username": username, "password": "WrongPassword123!"},
    )
    _assert_no_store(wrong, 401)

    me = client.get("/admin/auth/me")
    _assert_no_store(me, 200)

    logout_without_csrf = client.post("/admin/auth/logout")
    _assert_no_store(logout_without_csrf, 403)

    logout = client.post(
        "/admin/auth/logout",
        headers={"X-CSRF-Token": csrf},
    )
    _assert_no_store(logout, 200)

    me_after_logout = client.get("/admin/auth/me")
    _assert_no_store(me_after_logout, 401)

    anonymous = TestClient(app)
    admin_me_anonymous = anonymous.get("/admin/auth/me")
    _assert_no_store(admin_me_anonymous, 401)
    admin_login_validation = anonymous.post("/admin/auth/login", json={})
    _assert_no_store(admin_login_validation, 422)


# ------------------------------------------- existing headers / public cache
def test_auth_error_keeps_cors_and_security_headers_and_no_store(isolated_db):
    email = f"cache-cors-{uuid.uuid4().hex[:8]}@example.com"
    _create_user(isolated_db, email)
    client = TestClient(app)
    assert _login(client, email).status_code == 200

    # CSRF middleware rejection is an auth response error and must still carry
    # CORS + security headers plus no-store.
    rejected = client.post(
        "/auth/logout",
        headers={"Origin": "http://localhost:3000"},
    )
    _assert_no_store(rejected, 403)
    assert rejected.headers.get("access-control-allow-origin") == "http://localhost:3000"
    assert rejected.headers.get("access-control-allow-credentials") == "true"
    _assert_security_headers(rejected)


def test_public_endpoints_keep_their_normal_caching_behavior():
    client = TestClient(app)
    health = client.get("/health")
    assert health.status_code == 200
    assert "no-store" not in (health.headers.get("cache-control") or "")

    root = client.get("/")
    assert root.status_code == 200
    assert "no-store" not in (root.headers.get("cache-control") or "")
