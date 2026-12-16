"""Upload limits bound memory, not just the accepted file size.

The upload endpoint used to read the whole request body into memory and check
the 25 MB cap afterwards, so the cap never bounded memory: concurrent onboarding
uploads (many people at once, which is exactly when it matters) were limited by
the machine's RAM, and an oversize body was fully buffered before rejection.

These tests pin the bounded-read behaviour: an oversize body is refused with 413
before anything is stored, and a normal upload still lands byte-exact in the
storage backend. Storage layout is the object-key scheme
(``documents/<user-id>/<uuid4>.<ext>``); the local backend maps it into
``UPLOAD_DIR``.
"""
import hashlib
import os
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models.document import Document, DocumentStatus
from app.models.user import User, UserRole
from app.services import storage_service
from app.utils.password import hash_password

# The database is a temporary file under pytest's tmp_path_factory. The engine
# and the session factory are bound to it inside setup_db, so no engine exists
# at import time and the protected ./test_upload_limits.db file is never
# opened, changed or deleted.
TMP_DB_NAME = "test_document_upload_limits_test.db"
engine = None  # type: ignore[assignment]
TestingSessionLocal = None  # type: ignore[assignment]
_TEMP_DB_PATH = None

# The fixed database file this module must never create or modify. Its parent is
# the backend root, which is the directory pytest runs from.
LEGACY_DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "test_upload_limits.db",
)
# Recorded baseline of the fixed file, read read-only before the change, so any
# write by a test fails the safety check in TestDatabaseIsolation.
LEGACY_DB_SHA256 = "BD6F0615303C8524D33815A384F8009B6A49BB77AF228808158DED0910367603"
LEGACY_DB_SIZE = 843776

PASSWORD = "Password123!"


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    """Bind the module, and all its tests, to one temporary SQLite database.

    The module shares one database on purpose, because the module-scoped token
    fixture creates a user that every upload test authenticates as. Teardown
    restores the exact previous get_db override, disposes the temporary engine
    and clears the module globals, even when setup or a test fails.
    """
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    # Read before anything is installed, so teardown restores the exact previous
    # state, including "there was no override".
    _MISSING = object()
    previous = app.dependency_overrides.get(get_db, _MISSING)

    try:
        db_path = tmp_path_factory.mktemp("upload_limits") / TMP_DB_NAME
        _TEMP_DB_PATH = Path(db_path).resolve()
        assert str(_TEMP_DB_PATH) != os.path.abspath(LEGACY_DB_PATH), (
            "Fixture must not use the fixed legacy database path"
        )
        engine = create_engine(
            f"sqlite:///{db_path}", connect_args={"check_same_thread": False}
        )
        TestingSessionLocal = sessionmaker(
            autocommit=False, autoflush=False, bind=engine
        )
        Base.metadata.create_all(bind=engine)
        # Installed here, before any TestClient is built, never at import time.
        app.dependency_overrides[get_db] = override_get_db

        yield
    finally:
        try:
            if previous is _MISSING:
                app.dependency_overrides.pop(get_db, None)
            else:
                app.dependency_overrides[get_db] = previous
        finally:
            try:
                if engine is not None:
                    engine.dispose()
            finally:
                engine = None
                TestingSessionLocal = None
                _TEMP_DB_PATH = None


@pytest.fixture()
def upload_dir(tmp_path, monkeypatch):
    """A throwaway storage root so leftovers are observable."""
    directory = tmp_path / "uploads"
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(directory))
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 1)
    monkeypatch.setattr(settings, "STORAGE_BACKEND", "local")
    storage_service.reset_storage_backend_cache()
    yield directory
    storage_service.reset_storage_backend_cache()


@pytest.fixture(scope="module")
def token(setup_db):
    email = f"upload_limit_{uuid.uuid4().hex[:8]}@example.com"
    db = TestingSessionLocal()
    try:
        db.add(
            User(
                email=email,
                password_hash=hash_password(PASSWORD),
                role=UserRole.provider,
                full_name="Upload Limit",
            )
        )
        db.commit()
    finally:
        db.close()
    client = TestClient(app)
    try:
        resp = client.post("/auth/login", json={"email": email, "password": PASSWORD})
        assert resp.status_code == 200, resp.text
        return resp.json()["access_token"]
    finally:
        client.close()


def _upload(token: str, data: bytes, name: str = "notes.txt"):
    with TestClient(app) as client:
        return client.post(
            "/documents/upload",
            headers={"Authorization": f"Bearer {token}"},
            data={"document_type": "other"},
            files={"file": (name, data, "text/plain")},
        )


def test_oversize_upload_is_refused_and_leaves_no_stored_object(token, upload_dir):
    # MAX_UPLOAD_SIZE_MB is 1 for this module: one byte over the cap.
    resp = _upload(token, b"x" * (1024 * 1024 + 1))

    assert resp.status_code == 413, resp.text
    assert "File too large" in resp.text
    stored = list(upload_dir.rglob("*")) if upload_dir.exists() else []
    assert [p for p in stored if p.is_file()] == [], (
        f"rejected upload left a file behind: {stored}"
    )


def test_upload_within_the_limit_is_stored_byte_exact(token, upload_dir):
    payload = ("nhaav" * 10).encode()  # 70 bytes, under the 1 MB test cap

    resp = _upload(token, payload)

    assert resp.status_code == 200, resp.text
    key = resp.json()["document"]["file_url"]
    assert key.startswith("documents/")
    stored = [p for p in upload_dir.rglob("*") if p.is_file()]
    assert len(stored) == 1
    assert stored[0].read_bytes() == payload


def test_generic_upload_skips_ocr_and_waits_for_admin_review(token, upload_dir):
    payload = b"supporting document for admin review"

    resp = _upload(token, payload, "supporting.txt")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["document_type"] == "other"

    db = TestingSessionLocal()
    try:
        stored = (
            db.query(Document)
            .filter(Document.id == uuid.UUID(body["document"]["id"]))
            .first()
        )
        assert stored is not None
        assert stored.verification_status == DocumentStatus.pending
        assert stored.ocr_extracted_data is None
        assert stored.source is None
        assert stored.verification_score is None
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Database isolation
# ---------------------------------------------------------------------------

class TestDatabaseIsolation:
    """The module must run on a temporary database, never on the fixed file."""

    def test_engine_points_to_temporary_db_and_legacy_file_is_untouched(self):
        active_path = Path(engine.url.database).resolve()
        assert _TEMP_DB_PATH is not None, "setup_db did not bind a temporary database"
        assert active_path == _TEMP_DB_PATH, f"Engine uses {active_path}"
        assert active_path.name == TMP_DB_NAME
        assert active_path.exists()
        assert active_path != Path(LEGACY_DB_PATH).resolve()

        # The module session factory must yield sessions on that engine.
        session = TestingSessionLocal()
        try:
            assert session.bind.url == engine.url
        finally:
            session.close()

        # The FastAPI dependency override must yield a session on that engine.
        override_fn = app.dependency_overrides.get(get_db)
        assert override_fn is not None, "FastAPI get_db override is missing"
        generator = override_fn()
        override_session = next(generator)
        try:
            assert override_session.bind.url == engine.url
        finally:
            generator.close()

        # The fixed file must still exist and match its recorded baseline.
        assert os.path.exists(LEGACY_DB_PATH), "Legacy DB file should still exist (untouched)"
        assert os.path.getsize(LEGACY_DB_PATH) == LEGACY_DB_SIZE, (
            f"Legacy DB size changed: {os.path.getsize(LEGACY_DB_PATH)} != {LEGACY_DB_SIZE}"
        )
        with open(LEGACY_DB_PATH, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest().upper()
        assert digest == LEGACY_DB_SHA256, (
            f"Legacy DB content changed: {digest} != {LEGACY_DB_SHA256}"
        )
