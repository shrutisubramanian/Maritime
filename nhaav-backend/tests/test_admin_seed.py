"""Admin seeding — production-safe credentials.

Admin identity lives in the ``users`` table with ``role = admin`` (there is no
separate admin credential store; see app/routers/admin_auth.py). Covers:

- Public registration cannot create an admin account.
- Missing production admin configuration fails safely (no DB writes).
- The seed script never silently overwrites an existing admin password.
- An explicit --reset-password request rotates the password.
- Admin login works with environment-configured credentials.
- Normal client/provider authentication remains unaffected.
- The seed script never prints the password.

Isolation
---------
The database is a temporary file under pytest's ``tmp_path_factory``. The whole
module shares one database on purpose: the admin, client and provider accounts
created by the tests are used by the later tests. Nothing is dropped, here or at
teardown, so the fixed ``test_admin_seed.db`` file is never opened, created or
written. A safety test below proves it.
"""
import hashlib
import os
import sys
from datetime import datetime
from io import StringIO
from pathlib import Path
from typing import Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.database import Base, get_db
from app.models.user import User, UserRole
from app.seed_admin import seed_admin

# The fixed database file this module must never create or modify. Its parent
# is the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_admin_seed.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check below.
LEGACY_DB_SHA256 = "BDCE761CD8EB5BEAB7E750B868CA83B3A8EA712AC2358E5B4666B446810A348A"
LEGACY_DB_SIZE = 843776
LEGACY_DB_MTIME = "2026-12-08 19:35:22"

# These module-level names stay because the helpers and test bodies use them.
# The module-scoped fixture below binds them to the temporary database (and the
# TestClient to the overridden dependency) before the first test runs, and
# unbinds them at teardown.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
_TMP_DIR = None
# Built inside the module fixture, after the database and override exist.
client = None
_CLIENTS = []

ADMIN_EMAIL = "seed_admin_test@example.com"
ADMIN_PASSWORD = "Env-Secure-Pass-2026!"
OTHER_ADMIN_EMAIL = "seed_admin_2@example.com"
OTHER_ADMIN_PASSWORD = "Env-Secure-Pass-2027!"
CLIENT_EMAIL = "seed_client@example.com"
PROVIDER_EMAIL = "seed_provider@example.com"
USER_PASSWORD = "Password123!"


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
       file lives inside it -- never the fixed legacy path.
    2. A fresh engine and session factory are bound to the module globals, and
       tables are created in the temporary database only. Nothing is dropped.
    3. While the database is still empty, a fixture-time invariant checks that
       every table has zero rows.
    4. FastAPI's ``get_db`` dependency is overridden to the temporary session
       factory. Only then is the shared TestClient built, so it talks to the
       temporary engine from its first request.
    5. Teardown always runs: tracked clients are closed, the previous override
       is put back exactly (or removed if there was none), module globals are
       cleared and the temporary engine is disposed last.
    """
    _self = sys.modules[__name__]
    _engine = None

    # Anything an earlier module installed is restored, not dropped.
    _had_override = get_db in app.dependency_overrides
    _previous_override = app.dependency_overrides.get(get_db)

    try:
        # 1. Temporary database path (never the fixed legacy path).
        tmp_dir = tmp_path_factory.mktemp("admin_seed")
        db_path = tmp_dir / "admin_seed_test.db"
        assert os.path.abspath(str(db_path)) != os.path.abspath(LEGACY_DB_PATH), (
            "Fixture must not use the fixed legacy database path"
        )

        # 2. Fresh engine and session factory.
        _engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        _session_factory = sessionmaker(
            autocommit=False, autoflush=False, bind=_engine
        )

        # Schema in the temporary database only.
        Base.metadata.create_all(bind=_engine)

        # 3. Fixture-time invariant: the brand-new database has no rows.
        with _engine.connect() as _conn:
            for _table in Base.metadata.tables:
                _count = _conn.execute(text(f"SELECT count(*) FROM {_table}")).scalar()
                assert _count == 0, (
                    f"Fresh temporary {_table} should be empty, got {_count} rows"
                )

        _self.engine = _engine
        _self.TestingSessionLocal = _session_factory
        _self._TMP_DIR = str(tmp_dir)

        # 4. Override first, then build the shared client on the temp engine.
        app.dependency_overrides[get_db] = override_get_db

        # Own simulated client IP: per-IP auth budgets are process-wide, so this
        # module must not spend another module's login allowance.
        _client = TestClient(app, headers={"X-Forwarded-For": "198.51.100.31"})
        _CLIENTS.append(_client)
        _self.client = _client

        yield
    finally:
        # 5. Nested try/finally: one failing step must not stop the others.
        try:
            try:
                while _CLIENTS:
                    _CLIENTS.pop().close()
            finally:
                try:
                    if _had_override:
                        app.dependency_overrides[get_db] = _previous_override
                    else:
                        app.dependency_overrides.pop(get_db, None)
                finally:
                    _self.client = None
                    _self.engine = None
                    _self.TestingSessionLocal = None
                    _self._TMP_DIR = None
        finally:
            if _engine is not None:
                _engine.dispose()


def _session():
    return TestingSessionLocal()


def _admin_count(email: Optional[str] = None) -> int:
    """Count admin identities (users with role=admin)."""
    db = _session()
    try:
        query = db.query(User).filter(User.role == UserRole.admin)
        if email:
            query = query.filter(User.email == email)
        return query.count()
    finally:
        db.close()


def _login_admin(email: str, password: str):
    return client.post("/admin/auth/login", json={"email": email, "password": password})


# ── 1. Public registration cannot create an admin ──────────────────────────

def test_public_registration_cannot_create_admin():
    res = client.post("/auth/register", json={
        "email": "attacker_admin@example.com",
        "password": "Password123!",
        "role": "admin",
        "full_name": "Attacker",
    })
    assert res.status_code in (400, 403, 422), f"Admin registration should be rejected, got {res.status_code}"
    assert _admin_count("attacker_admin@example.com") == 0, "No admin may exist after rejected registration"


def test_public_registration_creates_only_client_and_provider():
    """Sanity: normal registration still works and never creates an admin row."""
    res = client.post("/auth/register", json={
        "email": CLIENT_EMAIL,
        "password": USER_PASSWORD,
        "role": "client",
        "full_name": "Seed Client",
    })
    assert res.status_code == 201
    res = client.post("/auth/register", json={
        "email": PROVIDER_EMAIL,
        "password": USER_PASSWORD,
        "role": "provider",
        "full_name": "Seed Provider",
    })
    assert res.status_code == 201
    assert _admin_count() == 0, "No admin should be created by public registration"


# ── 2. Missing production admin configuration fails safely ──────────────────

def test_missing_production_config_fails_safely(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)

    db = _session()
    try:
        with pytest.raises(RuntimeError, match="ADMIN_EMAIL and ADMIN_PASSWORD"):
            seed_admin(environment="production", db=db)
    finally:
        db.close()

    assert _admin_count() == 0, "No admin account may be created without production configuration"


def test_seed_skips_safely_in_development_without_credentials(monkeypatch, capsys):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)

    db = _session()
    try:
        result = seed_admin(environment="development", db=db)
    finally:
        db.close()

    assert result is None, "Seed should report 'skipped' in dev without env credentials"
    assert _admin_count() == 0, "Seed must not create an admin without credentials"
    assert "skipped" in capsys.readouterr().out


# ── 3. Seed creates admin from env; login works; password never printed ─────

def test_seed_creates_admin_from_env_and_login_works(monkeypatch, capsys):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ADMIN_EMAIL", ADMIN_EMAIL)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PASSWORD)
    monkeypatch.setenv("ADMIN_NAME", "Env Config Admin")

    old_stdout = sys.stdout
    sys.stdout = buf = StringIO()
    db = _session()
    try:
        result = seed_admin(db=db)
    finally:
        sys.stdout = old_stdout
        db.close()

    assert result == ADMIN_EMAIL
    assert _admin_count(ADMIN_EMAIL) == 1

    # Password (or any token) must never be printed.
    assert ADMIN_PASSWORD not in buf.getvalue()

    res = _login_admin(ADMIN_EMAIL, ADMIN_PASSWORD)
    assert res.status_code == 200, f"Admin login with configured credentials failed: {res.text}"
    assert "access_token" in res.json()


# ── 4. Seed never silently overwrites an existing password ──────────────────

def test_seed_does_not_overwrite_existing_password(monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", ADMIN_EMAIL)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PASSWORD)
    db = _session()
    try:
        seed_admin(db=db)
    finally:
        db.close()

    # Second run with a DIFFERENT password (no reset flag) must NOT rotate it.
    monkeypatch.setenv("ADMIN_PASSWORD", "Should-Not-Win-2026!")
    db = _session()
    try:
        result = seed_admin(db=db)
    finally:
        db.close()

    assert result == ADMIN_EMAIL
    assert _login_admin(ADMIN_EMAIL, ADMIN_PASSWORD).status_code == 200, \
        "Original password must still work after a non-reset seed run"
    assert _login_admin(ADMIN_EMAIL, "Should-Not-Win-2026!").status_code == 401, \
        "New password must NOT be applied without an explicit reset"


def test_seed_explicit_reset_rotates_password(monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", ADMIN_EMAIL)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PASSWORD)
    db = _session()
    try:
        seed_admin(db=db)
    finally:
        db.close()

    monkeypatch.setenv("ADMIN_PASSWORD", "Rotated-Pass-2026!")
    db = _session()
    try:
        result = seed_admin(reset_password=True, db=db)
    finally:
        db.close()

    assert result == ADMIN_EMAIL
    assert _login_admin(ADMIN_EMAIL, "Rotated-Pass-2026!").status_code == 200
    assert _login_admin(ADMIN_EMAIL, ADMIN_PASSWORD).status_code == 401


# ── 5. Admin login works with separately configured credentials ─────────────

def test_admin_login_with_second_configured_account(monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", OTHER_ADMIN_EMAIL)
    monkeypatch.setenv("ADMIN_PASSWORD", OTHER_ADMIN_PASSWORD)
    db = _session()
    try:
        seed_admin(db=db)
    finally:
        db.close()

    res = _login_admin(OTHER_ADMIN_EMAIL, OTHER_ADMIN_PASSWORD)
    assert res.status_code == 200, f"Admin login for second account failed: {res.text}"
    assert _login_admin(OTHER_ADMIN_EMAIL, "wrong-password").status_code == 401


# ── 6. Normal client/provider authentication remains unaffected ─────────────

def test_client_and_provider_auth_unaffected():
    res = client.post("/auth/login", json={"email": CLIENT_EMAIL, "password": USER_PASSWORD})
    assert res.status_code == 200, f"Client login should still work: {res.text}"

    res = client.post("/auth/login", json={"email": PROVIDER_EMAIL, "password": USER_PASSWORD})
    assert res.status_code == 200, f"Provider login should still work: {res.text}"

    client_token = client.post(
        "/auth/login", json={"email": CLIENT_EMAIL, "password": USER_PASSWORD}
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {client_token}"}
    res = client.get("/admin/verification/stats", headers=headers)
    assert res.status_code in (401, 403), "Client token must not access admin endpoints"


# ── Isolation safety check ───────────────────────────────────────────────────
def test_isolation_uses_tmp_path_never_legacy_db():
    """Prove the module's isolation invariants hold.

    1. The active engine is SQLite and its file is inside the module's own
       temporary directory, never the fixed ``test_admin_seed.db``.
    2. The FastAPI dependency override uses the temporary session factory.
    3. The fixed database file still exists and matches its recorded baseline.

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
        assert db_from_override.bind.url == _self.engine.url, (
            "get_db override does not use the temporary session factory"
        )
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
