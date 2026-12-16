"""
Admin read-only access to every profile.

The admin console may READ any profile a client or vendor created, for oversight.
These tests pin the boundaries of that power:

  * every role's profile is listed (clients and vendors), with per-section counts;
  * filters (role, status, search) narrow the same data;
  * the detail view carries the business facts an admin needs and NOTHING that
    could be used as a credential (no password hash, tokens or private paths);
  * the surface is read-only: no PUT/PATCH/DELETE, and non-admins are refused.

Isolation
---------
The database is a temporary file under pytest's ``tmp_path_factory``. The whole
module shares one database on purpose: the seeded admin, client, provider and
supplier accounts and their profiles are used by several tests. Nothing is
dropped, here or at teardown, so the fixed ``test_admin_profiles.db`` file is
never opened, created or written. A safety test below proves it.
"""
import hashlib
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
import jwt
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.profile import Profile, VerificationStatus
from app.models.user import User, UserRole

# The fixed database file this module must never create or modify. Its parent
# is the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_admin_profiles.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check below.
LEGACY_DB_SHA256 = "A083DAE315C966A0488FA32D49FE7BF3ECB32AD494A76D23A00A9709F2B9224B"
LEGACY_DB_SIZE = 843776
LEGACY_DB_MTIME = "2026-12-08 19:35:16"

# These module-level names stay because the helpers and test bodies use them.
# The module-scoped fixture below binds them to the temporary database before
# the first test runs, and unbinds them at teardown.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
_TMP_DIR = None
# TestClients the tests use; closed at teardown.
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
       every table has zero rows.
    4. FastAPI's ``get_db`` dependency is overridden to the temporary session
       factory, before any TestClient is built or used.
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
        tmp_dir = tmp_path_factory.mktemp("admin_profiles_readonly")
        db_path = tmp_dir / "admin_profiles_readonly_test.db"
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

        # 4. Override first. Every TestClient below talks to the temp engine.
        app.dependency_overrides[get_db] = override_get_db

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
                    _self.engine = None
                    _self.TestingSessionLocal = None
                    _self._TMP_DIR = None
        finally:
            if _engine is not None:
                _engine.dispose()


@pytest.fixture(scope="module")
def api():
    client = TestClient(app)
    # Tracked so teardown can close it.
    _CLIENTS.append(client)
    return client


def _token(user: User) -> dict:
    tok = jwt.encode({"sub": str(user.id)}, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    return {"Authorization": f"Bearer {tok}"}


def _account(db, role, company, status=VerificationStatus.pending, **profile_fields):
    user = User(
        email=f"{uuid.uuid4().hex[:8]}_{role.value}@nhaav.test",
        password_hash="not-a-real-hash",
        role=role,
        full_name=f"{company} Contact",
        phone="+91 90000 11111",
        is_verified=True,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    profile = Profile(
        user_id=user.id,
        company_name=company,
        verification_status=status,
        **profile_fields,
    )
    db.add(profile)
    db.commit()
    db.refresh(profile)
    return user, profile


@pytest.fixture(scope="module")
def directory(api):
    """Ids and headers only — ORM objects would be detached once the session closes."""
    db = TestingSessionLocal()
    try:
        admin, _ = _account(db, UserRole.admin, "Nhaav Admin")
        client, client_profile = _account(db, UserRole.client, "Acme Shipping", **{
            "country": "India",
            "contacts": [{"name": "Port Captain", "email": "captain@acme.test", "phone": "+91 90000 22222"}],
        })
        provider, provider_profile = _account(
            db,
            UserRole.provider,
            "Indus Underwater",
            status=VerificationStatus.verified,
            head_office="Mumbai",
            country="India",
            ports_served=["Cochin", "Chennai"],
            service_areas=["West coast"],
        )
        supplier, supplier_profile = _account(
            db, UserRole.supplier, "Kandla Chandlers", status=VerificationStatus.rejected
        )
        data = {
            "admin_headers": _token(admin),
            "client_headers": _token(client),
            "provider_headers": _token(provider),
            "supplier_email": supplier.email,
            "client_profile_id": str(client_profile.id),
            "provider_profile_id": str(provider_profile.id),
            "supplier_profile_id": str(supplier_profile.id),
        }
    finally:
        db.close()
    return data


class TestReadAccess:
    def test_admin_sees_every_client_and_vendor_profile(self, api, directory):
        resp = api.get("/admin/profiles", headers=directory["admin_headers"])
        assert resp.status_code == 200, resp.text
        body = resp.json()

        names = {row["company_name"] for row in body["data"]}
        assert {"Acme Shipping", "Indus Underwater", "Kandla Chandlers"} <= names
        # The admin's own account has no marketplace profile and is never listed.
        assert "Nhaav Admin" not in names

        counts = body["counts"]
        assert counts["client"] >= 1
        assert counts["vendor"] >= 2
        assert counts["all"] == counts["client"] + counts["vendor"]

    def test_role_and_status_filters_scope_the_directory(self, api, directory):
        headers = directory["admin_headers"]

        clients = api.get("/admin/profiles", params={"role": "client"}, headers=headers).json()
        assert {row["role"] for row in clients["data"]} == {"client"}

        vendors = api.get("/admin/profiles", params={"role": "vendor"}, headers=headers).json()
        assert {row["role"] for row in vendors["data"]} <= {"provider", "supplier"}
        assert "client" not in {row["role"] for row in vendors["data"]}

        rejected = api.get(
            "/admin/profiles", params={"verification_status": "rejected"}, headers=headers
        ).json()
        assert {row["verification_status"] for row in rejected["data"]} == {"rejected"}

        assert api.get(
            "/admin/profiles", params={"role": "nonsense"}, headers=headers
        ).status_code == 400

    def test_search_matches_company_and_email(self, api, directory):
        headers = directory["admin_headers"]
        by_company = api.get("/admin/profiles", params={"q": "indus"}, headers=headers).json()
        assert any(row["company_name"] == "Indus Underwater" for row in by_company["data"])

        email = directory["supplier_email"]
        by_email = api.get("/admin/profiles", params={"q": email}, headers=headers).json()
        assert {row["company_name"] for row in by_email["data"]} == {"Kandla Chandlers"}

    def test_detail_is_complete_but_carries_no_credentials(self, api, directory):
        headers = directory["admin_headers"]
        profile_id = directory["provider_profile_id"]
        resp = api.get(f"/admin/profiles/{profile_id}", headers=headers)
        assert resp.status_code == 200, resp.text
        body = resp.json()

        assert body["company_name"] == "Indus Underwater"
        assert body["head_office"] == "Mumbai"
        assert body["ports_served"] == ["Cochin", "Chennai"]
        assert body["service_areas"] == ["West coast"]
        assert body["read_only"] is True

        # Nothing that acts as a credential or leaks private storage.
        text = resp.text.lower()
        for forbidden in ("password", "refresh_token", "access_token", "brochure_path"):
            assert forbidden not in text, forbidden
        assert body["brochure_filename"] is None

    def test_client_profile_detail_is_readable(self, api, directory):
        headers = directory["admin_headers"]
        resp = api.get(
            f"/admin/profiles/{directory['client_profile_id']}", headers=headers
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["role"] == "client"
        assert body["contacts"][0]["name"] == "Port Captain"

    def test_unknown_profile_is_404(self, api, directory):
        resp = api.get(f"/admin/profiles/{uuid.uuid4()}", headers=directory["admin_headers"])
        assert resp.status_code == 404


class TestReadOnlyBoundary:
    def test_only_admins_can_read_the_directory(self, api, directory):
        assert api.get("/admin/profiles").status_code in (401, 403)
        # A vendor is authenticated but not an admin.
        assert api.get(
            "/admin/profiles", headers=directory["provider_headers"]
        ).status_code == 403
        assert api.get(
            f"/admin/profiles/{directory['client_profile_id']}",
            headers=directory["client_headers"],
        ).status_code == 403

    def test_no_write_verbs_exist(self, api, directory):
        headers = directory["admin_headers"]
        target = f"/admin/profiles/{directory['client_profile_id']}"
        for method in ("PUT", "PATCH", "DELETE"):
            response = api.request(
                method, target, json={"company_name": "Hacked"}, headers=headers
            )
            assert response.status_code == 405, (method, response.status_code)

        # And the collection cannot be written either.
        for method in ("POST", "PUT", "DELETE"):
            response = api.request(method, "/admin/profiles", json={}, headers=headers)
            assert response.status_code == 405, (method, response.status_code)

    def test_reading_a_profile_does_not_change_it(self, api, directory):
        headers = directory["admin_headers"]
        profile_id = directory["supplier_profile_id"]
        before = api.get(f"/admin/profiles/{profile_id}", headers=headers).json()
        api.get(f"/admin/profiles/{profile_id}", headers=headers)
        after = api.get(f"/admin/profiles/{profile_id}", headers=headers).json()
        assert before["verification_status"] == after["verification_status"]
        assert before["company_name"] == after["company_name"]


# ── Isolation safety check ───────────────────────────────────────────────────
def test_isolation_uses_tmp_path_never_legacy_db():
    """Prove the module's isolation invariants hold.

    1. The active engine is SQLite and its file is inside the module's own
       temporary directory, never the fixed ``test_admin_profiles.db``.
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
