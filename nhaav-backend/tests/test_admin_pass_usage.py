"""Admin pass-usage reporting: who is spending passes, when, and what is left.

Verifies the read-only admin view against the pass rows the entitlement system
already writes — no new tables, no fabricated figures.

Isolation
---------
The database is a temporary file under pytest's ``tmp_path_factory``. The whole
module shares one database on purpose: the seeded admin, client, empty account,
profiles, the 10-pass pack and the status changes made by earlier tests are used
by the later tests. Nothing is dropped, here or at teardown, so the fixed
``test_admin_pass_usage.db`` file is never opened, created or written. A safety
test below proves it.
"""
import hashlib
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app
from app.models.access_token import AccessToken, AccessTokenStatus
from app.models.profile import Profile, VerificationStatus
from app.models.user import User, UserRole
from app.services.access_token_service import AccessTokenService
from app.utils.password import hash_password

# The fixed database file this module must never create or modify. Its parent
# is the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_admin_pass_usage.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check below.
LEGACY_DB_SHA256 = "5926EDD5CF5B5D0D85995CC8DBE0BC6A9FD41C88AB7205513C4A36BD3B181BA6"
LEGACY_DB_SIZE = 843776
LEGACY_DB_MTIME = "2026-12-08 19:35:14"

# These module-level names stay because the helpers and test bodies use them.
# The module-scoped fixture below binds them to the temporary database before
# the first test runs, and unbinds them at teardown.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
_TMP_DIR = None
# TestClients the test bodies create; closed at teardown.
_CLIENTS = []

PASSWORD = "Password123!"
ADMIN_EMAIL = "passes_admin@nhaav.com"
CLIENT_EMAIL = "passes_client@nhaav.com"
EMPTY_EMAIL = "passes_nopack@nhaav.com"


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
       factory, then the shared users, profiles and the 10-pass pack are seeded.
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
        tmp_dir = tmp_path_factory.mktemp("admin_pass_usage")
        db_path = tmp_dir / "admin_pass_usage_test.db"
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

        # 4. Override first, then seed through the temporary factory.
        app.dependency_overrides[get_db] = override_get_db

        db = TestingSessionLocal()
        try:
            admin = User(
                email=ADMIN_EMAIL,
                password_hash=hash_password(PASSWORD),
                role=UserRole.admin,
                full_name="Pass Admin",
                is_verified=True,
            )
            client = User(
                email=CLIENT_EMAIL,
                password_hash=hash_password(PASSWORD),
                role=UserRole.client,
                full_name="Pass Client",
                is_verified=True,
            )
            empty = User(
                email=EMPTY_EMAIL,
                password_hash=hash_password(PASSWORD),
                role=UserRole.client,
                full_name="No Pack",
                is_verified=True,
            )
            db.add_all([admin, client, empty])
            db.flush()
            db.add_all(
                [
                    Profile(
                        user_id=client.id,
                        company_name="Pass Client Co",
                        verification_status=VerificationStatus.verified,
                    ),
                    Profile(
                        user_id=empty.id,
                        company_name="No Pack Co",
                        verification_status=VerificationStatus.verified,
                    ),
                ]
            )
            db.commit()

            # 10 passes, then one live session and one finished session.
            pack = AccessTokenService.provision_pack(
                db, client, token_count=10, source="admin_grant"
            )
            now = datetime.utcnow()
            tokens = (
                db.query(AccessToken)
                .filter(AccessToken.pack_id == pack.id)
                .order_by(AccessToken.created_at)
                .all()
            )
            tokens[0].status = AccessTokenStatus.active
            tokens[0].current_user_id = client.id
            tokens[0].activated_at = now - timedelta(hours=1)
            tokens[0].expires_at = now + timedelta(hours=5)
            tokens[1].status = AccessTokenStatus.consumed
            tokens[1].current_user_id = client.id
            tokens[1].activated_at = now - timedelta(hours=4)
            tokens[1].expires_at = now - timedelta(hours=0, minutes=-4)
            tokens[1].consumed_at = now - timedelta(hours=3)
            db.commit()
        finally:
            db.close()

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


def _login(email: str) -> TestClient:
    client = TestClient(app)
    # Tracked so teardown can close it even when an assertion fails.
    _CLIENTS.append(client)
    response = client.post(
        "/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    client.headers.update(
        {
            "X-Device-Id": f"test-{email}",
            "X-CSRF-Token": client.cookies.get("nhaav_csrf") or "",
        }
    )
    return client


def test_admin_sees_balances_and_last_use():
    admin = _login(ADMIN_EMAIL)
    response = admin.get("/admin/passes/usage")
    assert response.status_code == 200, response.text
    body = response.json()

    row = next(
        (item for item in body["data"] if item["email"] == CLIENT_EMAIL), None
    )
    assert row is not None, body
    assert row["total_passes"] == 10
    assert row["available_passes"] == 8
    assert row["active_passes"] == 1
    assert row["consumed_passes"] == 1
    assert row["expired_passes"] == 0
    assert row["company_name"] == "Pass Client Co"
    assert row["last_used_at"] is not None
    assert row["last_consumed_at"] is not None
    assert row["current_session"] is not None
    assert row["current_session"]["remaining_seconds"] > 4 * 3600
    assert row["current_session"]["activated_at"] is not None
    assert any(pack["source"] == "admin_grant" for pack in row["packs"])

    # An account with no passes owns no row at all.
    assert all(item["email"] != EMPTY_EMAIL for item in body["data"])

    totals = body["totals"]
    assert totals["accounts"] >= 1
    assert totals["available"] >= 8
    assert totals["consumed"] >= 1


def test_admin_sees_each_pass_with_timestamps():
    admin = _login(ADMIN_EMAIL)
    usage = admin.get("/admin/passes/usage").json()["data"]
    client_id = next(item["user_id"] for item in usage if item["email"] == CLIENT_EMAIL)

    response = admin.get(f"/admin/passes/usage/{client_id}")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["account"]["email"] == CLIENT_EMAIL
    assert len(body["passes"]) == 10
    activated = [p for p in body["passes"] if p["activated_at"]]
    consumed = [p for p in body["passes"] if p["consumed_at"]]
    assert len(activated) == 2
    assert len(consumed) == 1
    assert all(p["session_seconds"] > 0 for p in activated)
    statuses = {p["status"] for p in body["passes"]}
    assert "AVAILABLE" in statuses and "ACTIVE" in statuses and "CONSUMED" in statuses


def test_non_admin_is_refused():
    client = _login(CLIENT_EMAIL)
    assert client.get("/admin/passes/usage").status_code == 403
    usage = _login(ADMIN_EMAIL).get("/admin/passes/usage").json()["data"]
    client_id = next(item["user_id"] for item in usage if item["email"] == CLIENT_EMAIL)
    assert client.get(f"/admin/passes/usage/{client_id}").status_code == 403


def test_expired_session_is_reported_as_consumed():
    """A 6-hour pass past its expiry is swept to CONSUMED before reporting."""
    db = TestingSessionLocal()
    try:
        client = db.query(User).filter(User.email == CLIENT_EMAIL).first()
        active = (
            db.query(AccessToken)
            .filter(
                AccessToken.owner_user_id == client.id,
                AccessToken.status == AccessTokenStatus.active,
            )
            .first()
        )
        active.expires_at = datetime.utcnow() - timedelta(minutes=1)
        db.commit()

        admin = _login(ADMIN_EMAIL)
        row = next(
            item
            for item in admin.get("/admin/passes/usage").json()["data"]
            if item["email"] == CLIENT_EMAIL
        )
        assert row["active_passes"] == 0
        assert row["consumed_passes"] == 2
        assert row["available_passes"] == 8
        assert row["current_session"] is None
        assert row["last_consumed_at"] is not None
    finally:
        db.close()


# ── Isolation safety check ───────────────────────────────────────────────────
def test_isolation_uses_tmp_path_never_legacy_db():
    """Prove the module's isolation invariants hold.

    1. The active engine is SQLite and its file is inside the module's own
       temporary directory, never the fixed ``test_admin_pass_usage.db``.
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
