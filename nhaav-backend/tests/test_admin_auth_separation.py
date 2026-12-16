"""Admin/user auth separation.

Admin identity lives in the ``users`` table with ``role = admin`` and a separate
session at ``/admin/auth/*`` (see app/routers/admin_auth.py). There is no second
credential store. Covers:

 1. Client can register.
 2. Provider can register.
 3. Attempt to register as admin -> rejected.
 4. Client can login.
 5. Provider can login.
 6. Admin can login through /admin/auth/login.
 7. Client accessing /admin/* -> 403.
 8. Provider accessing /admin/* -> 403.
 9. Admin accessing /admin/* -> allowed.
10. Existing client/provider marketplace flows continue working.
11. An admin action takes effect (and stays admin-only).

Registration delivery goes to the console backend (forced for the whole test
session by conftest.py), so no real email is sent.

Isolation
---------
The database is a temporary file under pytest's ``tmp_path_factory``. The tests
in this module share state on purpose (accounts registered in one test are used
by later tests, and one admin is seeded once), so the database is created once
per module, not once per test. The fixed ``test_admin_auth.db`` file is never
opened, created, dropped or written; a safety test below proves it.
"""
import hashlib
import os
import sys
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import pytest

from app.main import app
from app.database import Base, get_db
from app.models.document import Document, DocumentType
from app.models.user import User, UserRole
from app.models.profile import Profile, VerificationStatus
from app.utils.password import hash_password

# The fixed database file this module must never create or modify. Its parent
# is the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_admin_auth.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check below.
LEGACY_DB_SHA256 = "D7FA34FD1BDE6C4F98D8B2C8D61E7D622E771D5B8B50561E75CED987F3B8B6DF"
LEGACY_DB_SIZE = 843776
LEGACY_DB_MTIME = "2026-12-08 19:35:02"

# These module-level names stay in place because the helpers and test bodies
# use them. The module-scoped fixture below binds them to the temporary
# database before the first test runs.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
client = None  # type: ignore[assignment]
_TMP_DIR = None


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def _module_db(tmp_path_factory):
    """Create one isolated SQLite database for the whole module.

    Lifecycle
    ---------
    1. A temporary directory is made with ``tmp_path_factory`` and the database
       file lives inside it -- never the fixed ``test_admin_auth.db`` path.
    2. A fresh engine and session factory are bound to the module globals.
    3. Tables are created in the temporary database only. Nothing is dropped,
       here or at teardown, so no shared file is ever touched.
    4. While the database is still empty (no test has run), a fixture-time
       invariant checks that every table has zero rows.
    5. FastAPI's ``get_db`` dependency is overridden to the temporary session
       factory, and only then is the shared TestClient built with the module's
       own simulated client IP.
    6. Teardown always runs: the client is closed, the previous override is put
       back exactly (or removed if there was none), module globals are cleared
       and the temporary engine is disposed last.
    """
    _self = sys.modules[__name__]

    # 1. Temporary database path (never the fixed legacy path).
    tmp_dir = tmp_path_factory.mktemp("admin_auth")
    db_path = tmp_dir / "admin_auth_test.db"
    assert os.path.abspath(str(db_path)) != os.path.abspath(LEGACY_DB_PATH), (
        "Fixture must not use the fixed legacy database path"
    )

    # Anything an earlier module installed is restored, not dropped.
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
        _session_factory = sessionmaker(
            autocommit=False, autoflush=False, bind=_engine
        )

        # 3. Schema in the temporary database only.
        Base.metadata.create_all(bind=_engine)

        # 4. Fixture-time invariant: the brand-new database has no rows.
        with _engine.connect() as _conn:
            for _table in Base.metadata.tables:
                _count = _conn.execute(text(f"SELECT count(*) FROM {_table}")).scalar()
                assert _count == 0, (
                    f"Fresh temporary {_table} should be empty, got {_count} rows"
                )

        # Rebind module-level names used by the helpers and test bodies.
        _self.engine = _engine
        _self.TestingSessionLocal = _session_factory
        _self._TMP_DIR = str(tmp_dir)

        # 5. FastAPI dependency override, then the shared client.
        app.dependency_overrides[get_db] = override_get_db

        # Own simulated client IP: per-IP auth budgets are process-wide, so this
        # module must not spend another module's login allowance.
        _client = TestClient(app, headers={"X-Forwarded-For": "198.51.100.32"})
        _self.client = _client

        yield
    finally:
        # 6. Nested try/finally: a client-close failure must not stop the
        # override restoration or engine disposal.
        try:
            if _client is not None:
                _client.close()
        finally:
            _self.client = None
            _self.TestingSessionLocal = None
            _self.engine = None
            _self._TMP_DIR = None

            try:
                if _had_override:
                    app.dependency_overrides[get_db] = _previous_override
                else:
                    app.dependency_overrides.pop(get_db, None)
            finally:
                if _engine is not None:
                    _engine.dispose()


CLIENT_EMAIL = "test_client_sep@example.com"
CLIENT_PASSWORD = "Password123!"
PROVIDER_EMAIL = "test_provider_sep@example.com"
PROVIDER_PASSWORD = "Password123!"
ADMIN_EMAIL = "admin_sep_test@nhaavmaritime.com"
ADMIN_PASSWORD = "Admin@123"
ADMIN_NAME = "Test Admin"


@pytest.fixture(scope="module")
def seed_admin(_module_db):
    """Seed a test admin as a User with role=admin (the only admin store)."""
    db = TestingSessionLocal()
    try:
        admin = db.query(User).filter(User.email == ADMIN_EMAIL).first()
        if not admin:
            admin = User(
                email=ADMIN_EMAIL,
                password_hash=hash_password(ADMIN_PASSWORD),
                role=UserRole.admin,
                full_name=ADMIN_NAME,
                is_verified=True,
            )
            db.add(admin)
            db.commit()
            db.refresh(admin)
        return str(admin.id)
    finally:
        db.close()


# ── Cases 1–3: Registration ──────────────────────────────────────────────────

def test_case_1_client_can_register():
    res = client.post("/auth/register", json={
        "email": CLIENT_EMAIL,
        "password": CLIENT_PASSWORD,
        "role": "client",
        "full_name": "Test Client User",
    })
    assert res.status_code == 201, f"Client registration failed: {res.text}"
    body = res.json()
    assert body["email"] == CLIENT_EMAIL
    assert body["role"] == "client"


def test_case_2_provider_can_register():
    res = client.post("/auth/register", json={
        "email": PROVIDER_EMAIL,
        "password": PROVIDER_PASSWORD,
        "role": "provider",
        "full_name": "Test Provider User",
    })
    assert res.status_code == 201, f"Provider registration failed: {res.text}"
    body = res.json()
    assert body["email"] == PROVIDER_EMAIL
    assert body["role"] == "provider"


def test_case_3_admin_registration_rejected():
    """Registering as 'admin' must be refused at the schema or service layer."""
    res = client.post("/auth/register", json={
        "email": "fake_admin@example.com",
        "password": "Password123!",
        "role": "admin",
    })
    assert res.status_code in (400, 403, 422), (
        f"Admin registration should be rejected, got {res.status_code}"
    )
    db = TestingSessionLocal()
    try:
        assert db.query(User).filter(User.email == "fake_admin@example.com").first() is None
    finally:
        db.close()


# ── Cases 4–6: Login ──────────────────────────────────────────────────────────

def test_case_4_client_can_login():
    res = client.post("/auth/login", json={"email": CLIENT_EMAIL, "password": CLIENT_PASSWORD})
    assert res.status_code == 200, f"Client login failed: {res.text}"
    assert "access_token" in res.json()


def test_case_5_provider_can_login():
    res = client.post("/auth/login", json={"email": PROVIDER_EMAIL, "password": PROVIDER_PASSWORD})
    assert res.status_code == 200, f"Provider login failed: {res.text}"
    assert "access_token" in res.json()


def test_case_6_admin_can_login(seed_admin):
    res = client.post("/admin/auth/login", json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    assert res.status_code == 200, f"Admin login failed: {res.text}"
    assert "access_token" in res.json()


# ── Cases 7–9: Access Control ─────────────────────────────────────────────────

def _login_token(path: str, email: str, password: str) -> str:
    """Log in and return the token, failing with the server's own answer.

    A bare ``["access_token"]`` lookup turned any refusal (409 device conflict,
    403 no active pass, 429 rate limit) into an opaque KeyError.
    """
    res = client.post(path, json={"email": email, "password": password})
    assert res.status_code == 200, f"Login for {email} failed: {res.status_code} {res.text}"
    token = res.json().get("access_token")
    assert token, f"Login for {email} returned no token: {res.text}"
    return token


def _get_client_token() -> str:
    return _login_token("/auth/login", CLIENT_EMAIL, CLIENT_PASSWORD)


def _get_provider_token() -> str:
    return _login_token("/auth/login", PROVIDER_EMAIL, PROVIDER_PASSWORD)


def _get_admin_token() -> str:
    return _login_token("/admin/auth/login", ADMIN_EMAIL, ADMIN_PASSWORD)


def test_case_7_client_cannot_access_admin():
    headers = {"Authorization": f"Bearer {_get_client_token()}"}
    res = client.get("/admin/verification/stats", headers=headers)
    assert res.status_code in (401, 403), f"Client should be denied, got {res.status_code}"


def test_case_8_provider_cannot_access_admin():
    headers = {"Authorization": f"Bearer {_get_provider_token()}"}
    res = client.get("/admin/verification/stats", headers=headers)
    assert res.status_code in (401, 403), f"Provider should be denied, got {res.status_code}"


def test_case_9_admin_can_access_admin(seed_admin):
    headers = {"Authorization": f"Bearer {_get_admin_token()}"}
    res = client.get("/admin/verification/stats", headers=headers)
    assert res.status_code == 200, f"Admin should get 200, got {res.status_code}"
    assert "pending" in res.json()


# ── Case 10: Marketplace flows ────────────────────────────────────────────────

def test_case_10_marketplace_locked_until_verified_and_subscribed():
    # An authenticated but un-verified / un-subscribed account is confined to
    # its profile: the marketplace refuses it with a clear 403.
    headers = {"Authorization": f"Bearer {_get_client_token()}"}
    res = client.get("/marketplace/category-groups", headers=headers)
    assert res.status_code == 403, f"Locked account must be refused, got {res.status_code}"
    assert res.json()["detail"]["code"] == "onboarding_incomplete"


# ── Case 11: Admin action takes effect ───────────────────────────────────────

def test_case_11_admin_action_takes_effect(seed_admin):
    """An admin verification action changes state, and only an admin can do it."""
    db = TestingSessionLocal()
    try:
        provider = db.query(User).filter(User.email == PROVIDER_EMAIL).first()
        profile = db.query(Profile).filter(Profile.user_id == provider.id).first()
        if profile is None:
            profile = Profile(
                user_id=provider.id,
                company_name="Sep Test Co",
                verification_status=VerificationStatus.pending,
            )
            db.add(profile)
            db.commit()
            db.refresh(profile)
        # An approval is refused until the reviewer has a document to look at
        # (admin_verification._approval_blockers), so the vendor submits one
        # first — the same order a real account goes through.
        has_document = (
            db.query(Document).filter(Document.user_id == provider.id).first()
            is not None
        )
        if not has_document:
            db.add(
                Document(
                    user_id=provider.id,
                    document_type=DocumentType.vendor_registration,
                    file_url="https://storage.example.com/vendor-registration.pdf",
                    name="Vendor registration",
                )
            )
            db.commit()
        profile_id = profile.id
    finally:
        db.close()

    # A non-admin cannot perform the action.
    client_headers = {"Authorization": f"Bearer {_get_client_token()}"}
    denied = client.post(
        f"/admin/verification/providers/{profile_id}/action",
        json={"action": "approve", "reason": "should be denied"},
        headers=client_headers,
    )
    assert denied.status_code in (401, 403)

    # The admin can, and the profile is actually verified.
    admin_headers = {"Authorization": f"Bearer {_get_admin_token()}"}
    res = client.post(
        f"/admin/verification/providers/{profile_id}/action",
        json={"action": "approve", "reason": "Sep test approval"},
        headers=admin_headers,
    )
    assert res.status_code == 200, f"Admin action failed: {res.text}"

    db = TestingSessionLocal()
    try:
        refreshed = db.query(Profile).filter(Profile.id == profile_id).first()
        assert refreshed.verification_status == VerificationStatus.verified
    finally:
        db.close()


# ── Isolation safety check ───────────────────────────────────────────────────
def test_isolation_uses_tmp_path_never_legacy_db():
    """Prove the module's isolation invariants hold.

    1. The active engine is SQLite and its file is inside the module's own
       temporary directory, never the fixed ``test_admin_auth.db``.
    2. The FastAPI dependency override resolves to the temporary engine.
    3. The fixed database file still matches its recorded baseline.

    Emptiness is not checked here: this test runs after the other tests have
    written rows on purpose. The fixture checks that the fresh database has no
    rows, immediately after ``create_all`` and before any test runs.
    """
    _self = sys.modules[__name__]

    # 1. Active engine: SQLite, inside the module temp dir, not the legacy file.
    assert _self.engine is not None, "Module-scoped fixture did not run"
    active_url = str(_self.engine.url)
    assert active_url.startswith("sqlite:///"), f"Engine is not SQLite: {active_url}"
    active_path = Path(active_url.removeprefix("sqlite:///")).resolve()
    assert _self._TMP_DIR is not None, "Module temp directory is not recorded"
    assert Path(_self._TMP_DIR).resolve() in active_path.parents, (
        f"Engine file is not under the module temp dir: {active_path}"
    )
    assert active_path != Path(LEGACY_DB_PATH).resolve(), (
        f"Engine is using the fixed legacy path: {active_url}"
    )

    # 2. The override must resolve to the temporary engine.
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

    # 3. The fixed file must exist and still match its recorded baseline.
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
