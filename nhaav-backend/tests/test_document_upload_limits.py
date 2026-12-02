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
import uuid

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

SQLALCHEMY_DATABASE_URL = "sqlite:///./test_upload_limits.db"
engine = create_engine(
    SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

PASSWORD = "Password123!"


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    app.dependency_overrides[get_db] = override_get_db
    yield
    app.dependency_overrides.pop(get_db, None)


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
def token():
    client = TestClient(app)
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
    resp = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _upload(token: str, data: bytes, name: str = "notes.txt"):
    return TestClient(app).post(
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
