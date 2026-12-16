"""Admin verification endpoints — contract tests.

Admin identity lives in the ``users`` table with ``role = admin`` (there is no
separate admin credential store). The ``/admin/verification/*`` routes require
that role via their ``_require_admin`` dependency, which reads
``get_current_user``; these tests override that dependency to act as an admin
(and, for the denial case, as a non-admin).

Isolation
---------
The database is a temporary file under pytest's ``tmp_path_factory``. The whole
module shares one database on purpose: the seeded provider, profile and admin
rows are created once and used by several tests. Nothing is dropped, here or at
teardown, so the fixed ``test_admin_verification_api.db`` file is never opened,
created or written. A safety test below proves it.
"""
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
from app.middleware.auth_guard import get_current_user
from app.models.user import User, UserRole
from app.models.profile import Profile, VerificationStatus
from app.utils.password import hash_password

# The fixed database file this module must never create or modify. Its parent
# is the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_admin_verification_api.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check below.
LEGACY_DB_SHA256 = "501835177110FF12AF53446D17C2882519F6B882241AE05146BD037C3745C67B"
LEGACY_DB_SIZE = 843776
LEGACY_DB_MTIME = "2026-12-08 19:35:42"

# These module-level names stay because the tests use them. The module-scoped
# fixture below binds them to the temporary database before the first test runs,
# and unbinds them at teardown.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
client = None  # type: ignore[assignment]
_TMP_DIR = None
# TestClients the module uses; closed at teardown.
_CLIENTS = []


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
       every table has zero rows, then the provider, profile and admin rows are
       seeded.
    4. Both FastAPI overrides (``get_db`` and ``get_current_user``) are saved,
       installed, and only then is the shared ``TestClient`` built.
    5. Teardown always runs: tracked clients are closed, each previous override
       is put back exactly (or removed if the key was absent), module globals are
       cleared and the temporary engine is disposed last.
    """
    _self = sys.modules[__name__]
    _engine = None

    # Anything an earlier module installed is restored, not dropped.
    _had_db_override = get_db in app.dependency_overrides
    _previous_db_override = app.dependency_overrides.get(get_db)
    _had_user_override = get_current_user in app.dependency_overrides
    _previous_user_override = app.dependency_overrides.get(get_current_user)

    try:
        # 1. Temporary database path (never the fixed legacy path).
        tmp_dir = tmp_path_factory.mktemp("admin_verification")
        db_path = tmp_dir / "admin_verification_test.db"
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

        # Seed the provider, profile and admin rows.
        db = TestingSessionLocal()
        try:
            provider = User(
                email="admin_verif_provider@example.com",
                password_hash=hash_password("Password123!"),
                role=UserRole.provider,
                full_name="Verif Provider",
                is_verified=True,
            )
            db.add(provider)
            db.flush()
            db.add(
                Profile(
                    user_id=provider.id,
                    company_name="Verif Co",
                    verification_status=VerificationStatus.pending,
                )
            )
            admin = User(
                email="admin_verif_admin@example.com",
                password_hash=hash_password("Admin123!"),
                role=UserRole.admin,
                full_name="Verif Admin",
                is_verified=True,
            )
            db.add(admin)
            db.commit()
            db.refresh(admin)
            # Detach so the override can read attributes after this session closes.
            db.expunge(admin)
            admin_user = admin
        finally:
            db.close()

        # 4. Both overrides first. Every request below talks to the temp engine.
        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_current_user] = lambda: admin_user

        client = TestClient(app)
        _CLIENTS.append(client)
        _self.client = client

        yield
    finally:
        # 5. Nested try/finally: one failing step must not stop the others.
        try:
            try:
                try:
                    while _CLIENTS:
                        _CLIENTS.pop().close()
                finally:
                    try:
                        if _had_db_override:
                            app.dependency_overrides[get_db] = _previous_db_override
                        else:
                            app.dependency_overrides.pop(get_db, None)
                    finally:
                        if _had_user_override:
                            app.dependency_overrides[get_current_user] = (
                                _previous_user_override
                            )
                        else:
                            app.dependency_overrides.pop(get_current_user, None)
            finally:
                _self.engine = None
                _self.TestingSessionLocal = None
                _self.client = None
                _self._TMP_DIR = None
        finally:
            if _engine is not None:
                _engine.dispose()


class TestAdminVerificationAPI:
    def test_stats_returns_queue_counts(self):
        res = client.get("/admin/verification/stats")
        assert res.status_code == 200, res.text
        data = res.json()
        for key in ("pending", "approved", "under_review", "rejected"):
            assert key in data

    def test_providers_listing_has_data_and_total(self):
        res = client.get("/admin/verification/providers")
        assert res.status_code == 200, res.text
        body = res.json()
        assert "data" in body and "total" in body
        assert body["total"] >= 1

    def test_provider_detail_has_expected_fields(self):
        listing = client.get("/admin/verification/providers").json()["data"]
        assert listing, "expected at least one verifiable provider"
        profile_id = listing[0]["id"]
        res = client.get(f"/admin/verification/providers/{profile_id}")
        assert res.status_code == 200, res.text
        detail = res.json()
        assert "company_name" in detail
        assert "ocr_comparisons" in detail

    def test_non_admin_is_denied(self):
        """A signed-in client/provider must NOT reach the admin verification API."""
        client_user = User(
            email="admin_verif_client@example.com",
            password_hash=hash_password("Password123!"),
            role=UserRole.client,
            full_name="Verif Client",
            is_verified=True,
        )
        app.dependency_overrides[get_current_user] = lambda: client_user
        try:
            res = client.get("/admin/verification/stats")
            assert res.status_code == 403, res.text
        finally:
            # Restore the admin identity for any later test in this module.
            db = TestingSessionLocal()
            try:
                admin_user = (
                    db.query(User)
                    .filter(User.email == "admin_verif_admin@example.com")
                    .one()
                )
            finally:
                db.close()
            app.dependency_overrides[get_current_user] = lambda: admin_user


# ── Isolation safety check ───────────────────────────────────────────────────
def test_isolation_uses_tmp_path_never_legacy_db():
    """Prove the module's isolation invariants hold.

    1. The active engine is SQLite and its file is inside the module's own
       temporary directory, never the fixed ``test_admin_verification_api.db``.
    2. The ``get_db`` override creates sessions bound to the temporary engine.
    3. The ``get_current_user`` override resolves to the seeded admin identity.
    4. The fixed database file still exists and matches its recorded baseline.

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

    # 2. The get_db override must make sessions on the temporary engine.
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

    # 3. The get_current_user override must resolve to the seeded admin.
    user_override = app.dependency_overrides.get(get_current_user)
    assert user_override is not None, "FastAPI get_current_user override is missing"
    current_user = user_override()
    assert current_user.email == "admin_verif_admin@example.com", (
        f"get_current_user override is not the seeded admin: {current_user.email}"
    )
    assert current_user.role == UserRole.admin, (
        f"get_current_user override has the wrong role: {current_user.role}"
    )

    # 4. The fixed file must exist and still match its recorded baseline.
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
