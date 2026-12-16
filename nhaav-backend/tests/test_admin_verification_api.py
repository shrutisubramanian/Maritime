"""Regression tests for the /admin/verification API and the secured
profile/document verification endpoints.

Pins:
  * anonymous  -> 401
  * non-admin  -> 403
  * admin      -> can list, approve, reject (profile + document)
  * rejection never yields a verified status
  * the verifier identity is stored on documents
  * document files are admin-only

Isolation
---------
Every test gets its own SQLite database under pytest's ``tmp_path``: the
``seeded`` fixture builds fresh rows per test, so the database must be fresh
too. Nothing is dropped, here or at teardown, so the fixed
``test_admin_verification_api.db`` file is never opened, created or written.
A safety test below proves it.
"""
import hashlib
import os
import sys
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The app's own SessionLocal (used by the rate-limit middleware, which does not
# go through the get_db dependency) must not point at the protected legacy file,
# and it must not inherit a DATABASE_URL exported by the caller. Each test
# process therefore gets its own uniquely named scratch SQLite file under the
# system temp directory. The tests themselves use their own temporary engine,
# installed per test below.
_SCRATCH_DIR = tempfile.mkdtemp(prefix="nhaav_admin_verification_api_")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(
    _SCRATCH_DIR, "scaffold.db"
)
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("ENVIRONMENT", "development")

import pytest
from fastapi.testclient import TestClient
import jwt
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.document import Document, DocumentStatus, DocumentType
from app.models.profile import Profile, VerificationStatus
from app.models.user import User, UserRole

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

# These module-level names stay because the tests use them. The per-test fixture
# below binds them to that test's temporary database before the test runs, and
# unbinds them at teardown.
engine = None
TestingSessionLocal = None  # type: ignore[assignment]
client = None  # type: ignore[assignment]
_TMP_DIR = None
# TestClients the current test uses; closed at teardown.
_CLIENTS = []


def _override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _isolate_db(tmp_path):
    """Give this test one isolated SQLite database.

    Lifecycle
    ---------
    1. The database file lives in this test's ``tmp_path`` -- never the fixed
       legacy path.
    2. A fresh engine and session factory are bound to the module globals, and
       tables are created in the temporary database only. Nothing is dropped.
    3. While the database is still empty, a fixture-time invariant checks that
       every table has zero rows.
    4. The previous ``get_db`` override is saved (and whether the key existed),
       the temporary override is installed, and only then is the
       ``TestClient`` built -- so ``seeded`` and the tests always talk to the
       temporary engine.
    5. Teardown always runs: the client is closed, the previous override is put
       back exactly (or removed if the key was absent), module globals are
       cleared, and the temporary engine is disposed last.
    """
    _self = sys.modules[__name__]
    _engine = None

    # Anything an earlier module installed is restored, not dropped.
    _had_override = get_db in app.dependency_overrides
    _previous_override = app.dependency_overrides.get(get_db)

    try:
        # 1. Temporary database path (never the fixed legacy path).
        db_path = tmp_path / "admin_verification_api_test.db"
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
        _self._TMP_DIR = str(tmp_path)

        # 4. Override first, then the client. ``seeded`` runs only after both.
        app.dependency_overrides[get_db] = _override_get_db

        _client = TestClient(app)
        _CLIENTS.append(_client)
        _self.client = _client

        yield
    finally:
        # 5. Nested try/finally: one failing step must not stop the others.
        try:
            try:
                try:
                    while _CLIENTS:
                        _CLIENTS.pop().close()
                finally:
                    if _had_override:
                        app.dependency_overrides[get_db] = _previous_override
                    else:
                        app.dependency_overrides.pop(get_db, None)
            finally:
                _self.engine = None
                _self.TestingSessionLocal = None
                _self.client = None
                _self._TMP_DIR = None
        finally:
            if _engine is not None:
                _engine.dispose()


def _auth(user_id: str) -> dict:
    token = jwt.encode(
        {"sub": str(user_id)}, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def seeded():
    db = TestingSessionLocal()
    admin = User(email="admin@x.io", password_hash="x", role=UserRole.admin)
    provider = User(
        email="provider@x.io", password_hash="x", role=UserRole.provider, full_name="Capt A"
    )
    db.add_all([admin, provider])
    db.commit()
    profile = Profile(
        user_id=provider.id,
        company_name="Acme Marine",
        verification_status=VerificationStatus.pending,
    )
    document = Document(
        user_id=provider.id,
        document_type=DocumentType.kyc_due_diligence,
        name="kyc.pdf",
        file_url="uploads/does-not-exist.pdf",
        verification_status=DocumentStatus.pending,
    )
    db.add_all([profile, document])
    db.commit()
    ctx = {
        "admin_id": str(admin.id),
        "provider_id": str(provider.id),
        "profile_id": str(profile.id),
        "document_id": str(document.id),
    }
    db.close()
    return ctx


# --------------------------------------------------------------- authorization
def test_anonymous_is_rejected(seeded):
    assert client.get("/admin/verification/stats").status_code == 401
    assert client.get("/admin/verification/providers").status_code == 401
    assert client.get("/admin/verification/documents").status_code == 401
    assert client.post(
        f"/admin/verification/providers/{seeded['profile_id']}/action", json={"action": "approve"}
    ).status_code == 401
    assert client.post(
        f"/admin/verification/documents/{seeded['document_id']}/action", json={"action": "approve"}
    ).status_code == 401
    assert client.get(
        f"/admin/verification/documents/{seeded['document_id']}/file"
    ).status_code == 401


def test_non_admin_is_forbidden(seeded):
    headers = _auth(seeded["provider_id"])
    assert client.get("/admin/verification/stats", headers=headers).status_code == 403
    assert client.get("/admin/verification/providers", headers=headers).status_code == 403
    assert client.get("/admin/verification/documents", headers=headers).status_code == 403
    assert client.get(
        f"/admin/verification/providers/{seeded['profile_id']}", headers=headers
    ).status_code == 403
    assert client.post(
        f"/admin/verification/providers/{seeded['profile_id']}/action",
        json={"action": "approve"},
        headers=headers,
    ).status_code == 403


# ------------------------------------------------------------------- lifecycle
def test_admin_stats_and_listing(seeded):
    headers = _auth(seeded["admin_id"])
    stats = client.get("/admin/verification/stats", headers=headers).json()
    assert stats["pending"] == 1 and stats["approved"] == 0 and stats["total"] == 1

    listing = client.get("/admin/verification/providers", headers=headers).json()
    assert listing["total"] == 1
    assert listing["data"][0]["company_name"] == "Acme Marine"


def test_admin_document_register_shows_sender_and_status(seeded):
    headers = _auth(seeded["admin_id"])
    resp = client.get("/admin/verification/documents", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 1

    item = body["data"][0]
    assert item["id"] == seeded["document_id"]
    assert item["name"] == "kyc.pdf"
    assert item["verification_status"] == "pending"
    assert item["uploader"]["email"] == "provider@x.io"
    assert item["uploader"]["full_name"] == "Capt A"
    assert item["uploader"]["company_name"] == "Acme Marine"
    assert item["uploader"]["role"] == "provider"
    assert body["counts"]["pending"] == 1


def test_admin_document_register_tracks_review_and_filters(seeded):
    headers = _auth(seeded["admin_id"])
    rejected = client.post(
        f"/admin/verification/documents/{seeded['document_id']}/action",
        json={"action": "reject", "reason": "Illegible scan"},
        headers=headers,
    )
    assert rejected.status_code == 200, rejected.text

    resp = client.get(
        "/admin/verification/documents",
        params={"status": "rejected", "q": "Acme"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 1
    assert body["counts"]["rejected"] == 1
    item = body["data"][0]
    assert item["verification_status"] == "rejected"
    assert item["reviewed_at"] is not None


def test_admin_approve_provider_marks_verified(seeded):
    """Vendor approval is document-only: no platform fee and no passes.

    Suppliers and service providers have no usage passes and no session time
    limit. What they pay for is listing showcase time, verified separately in
    the listing-fee queue (tests/test_vendor_showcase.py).
    """
    headers = _auth(seeded["admin_id"])
    resp = client.post(
        f"/admin/verification/providers/{seeded['profile_id']}/action",
        json={"action": "approve"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["passes_granted"] is None

    db = TestingSessionLocal()
    profile = db.query(Profile).filter(Profile.id == uuid.UUID(seeded["profile_id"])).first()
    assert profile.verification_status == VerificationStatus.verified
    db.close()


def test_admin_reject_provider_records_reason(seeded):
    headers = _auth(seeded["admin_id"])
    resp = client.post(
        f"/admin/verification/providers/{seeded['profile_id']}/action",
        json={"action": "reject", "reason": "Tax ID missing"},
        headers=headers,
    )
    assert resp.status_code == 200

    db = TestingSessionLocal()
    profile = db.query(Profile).filter(Profile.id == uuid.UUID(seeded["profile_id"])).first()
    assert profile.verification_status == VerificationStatus.rejected
    assert (profile.profile_metadata or {}).get("verification_reason") == "Tax ID missing"
    db.close()


def test_admin_reject_document_stores_verifier(seeded):
    headers = _auth(seeded["admin_id"])

    # A rejection carries a reason; the reviewer's note is what the account is
    # shown, so the server refuses one without it.
    refused = client.post(
        f"/admin/verification/documents/{seeded['document_id']}/action",
        json={"action": "reject"},
        headers=headers,
    )
    assert refused.status_code == 422

    resp = client.post(
        f"/admin/verification/documents/{seeded['document_id']}/action",
        json={"action": "reject", "reason": "Illegible scan"},
        headers=headers,
    )
    assert resp.status_code == 200

    db = TestingSessionLocal()
    document = db.query(Document).filter(Document.id == uuid.UUID(seeded["document_id"])).first()
    assert document.verification_status == DocumentStatus.rejected
    assert str(document.verified_by) == seeded["admin_id"]
    assert document.verified_at is not None
    db.close()


def test_document_file_is_admin_only(seeded):
    # Anonymous / non-admin never reach the file; admin gets 404 only because the
    # fixture points at a path that does not exist on disk.
    assert client.get(
        f"/admin/verification/documents/{seeded['document_id']}/file"
    ).status_code == 401
    assert client.get(
        f"/admin/verification/documents/{seeded['document_id']}/file",
        headers=_auth(seeded["provider_id"]),
    ).status_code == 403
    assert client.get(
        f"/admin/verification/documents/{seeded['document_id']}/file",
        headers=_auth(seeded["admin_id"]),
    ).status_code == 404


# ------------------------------------------- secured verify endpoints (parity)
def test_document_verify_endpoint_requires_admin(seeded):
    path = f"/documents/{seeded['document_id']}/verify"
    assert client.put(path).status_code == 401
    assert client.put(path, headers=_auth(seeded["provider_id"])).status_code == 403
    assert client.put(path, headers=_auth(seeded["admin_id"])).status_code == 200


def test_profile_verify_endpoint_requires_admin(seeded):
    path = f"/profiles/{seeded['profile_id']}/verify"
    assert client.put(path).status_code == 401
    assert client.put(path, headers=_auth(seeded["provider_id"])).status_code == 403
    assert client.put(path, headers=_auth(seeded["admin_id"])).status_code == 200


# ── Isolation safety check ───────────────────────────────────────────────────
def test_isolation_uses_tmp_path_never_legacy_db(tmp_path):
    """Prove this test's isolation invariants hold.

    1. The active engine is SQLite and its file is inside this test's
       temporary directory, never the fixed ``test_admin_verification_api.db``.
    2. The ``get_db`` override yields sessions bound to the temporary engine.
    3. The ``TestClient`` drives the active app with that override installed.
    4. The fixed database file still exists and matches its recorded baseline.

    Emptiness is not checked here: the ``seeded`` fixture may already have
    written rows. The fixture itself checks emptiness right after ``create_all``
    and before any seeding.
    """
    _self = sys.modules[__name__]

    # 1. Active engine: SQLite, inside this test's temp dir, not the legacy file.
    assert _self.engine is not None, "Per-test fixture did not run"
    active_url = str(_self.engine.url)
    assert active_url.startswith("sqlite:///"), f"Engine is not SQLite: {active_url}"
    active_path = Path(active_url.removeprefix("sqlite:///")).resolve()
    assert _self._TMP_DIR is not None, "Test temp directory is not recorded"
    assert Path(_self._TMP_DIR).resolve() == Path(tmp_path).resolve(), (
        f"Recorded temp dir is not this test's tmp_path: {_self._TMP_DIR}"
    )
    assert Path(_self._TMP_DIR).resolve() in active_path.parents, (
        f"Engine file is not under the test temp dir: {active_path}"
    )
    assert active_path != Path(LEGACY_DB_PATH).resolve(), (
        f"Engine is using the fixed legacy path: {active_url}"
    )

    # 2. The override must make sessions on the temporary engine.
    override_fn = app.dependency_overrides.get(get_db)
    assert override_fn is not None, "FastAPI get_db override is missing"
    assert override_fn is _override_get_db, "get_db override is not this module's"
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

    # 3. The client drives the active app, with the same override installed.
    assert _self.client is not None, "TestClient is not bound"
    assert _self.client.app is app, "TestClient is not using the active app"
    assert app.dependency_overrides.get(get_db) is _override_get_db, (
        "TestClient would not see the temporary override"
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
