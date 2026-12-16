"""Corrupt PDFs get a clear error; readable files keep their workflow.

Rules these tests pin:

  * a structurally invalid PDF is refused with a clear 400 message before it
    is stored — no orphaned storage object and no document row;
  * a password-protected PDF is refused the same way with a matching message;
  * an unsupported file type stays a 415;
  * a valid PDF still uploads and extracts normally (or waits for admin review
    when uploaded as a general document);
  * an unexpected processing failure is not reported as success, carries a safe
    reason (never the internal exception), keeps its stored file referenced and
    keeps the row;
  * a readable document that only needs a human to classify it stays pending
    for manual review instead of being auto-rejected.
"""
import os
import uuid
from pathlib import Path

import fitz
import jwt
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

engine = None
TestingSessionLocal = None
_TEMP_DB_PATH = None
TMP_DB_NAME = "test_document_pdf_validation_test.db"
PASSWORD = "Password123!"


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(scope="module", autouse=True)
def setup_db(tmp_path_factory):
    global engine, TestingSessionLocal, _TEMP_DB_PATH

    _MISSING = object()
    previous_override = app.dependency_overrides.get(get_db, _MISSING)
    temp_engine = None
    try:
        db_path = tmp_path_factory.mktemp("document_pdf_validation") / TMP_DB_NAME
        _TEMP_DB_PATH = Path(db_path).resolve()

        temp_engine = create_engine(
            f"sqlite:///{db_path}",
            connect_args={"check_same_thread": False},
        )
        temp_session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=temp_engine
        )
        Base.metadata.create_all(bind=temp_engine)

        engine = temp_engine
        TestingSessionLocal = temp_session_local
        app.dependency_overrides[get_db] = override_get_db

        db = TestingSessionLocal()
        try:
            db.add(
                User(
                    email="pdf_uploader@example.com",
                    password_hash="x",
                    role=UserRole.provider,
                    full_name="PDF Uploader Co",
                    is_verified=True,
                )
            )
            db.commit()
        finally:
            db.close()
        yield
    finally:
        try:
            if previous_override is _MISSING:
                app.dependency_overrides.pop(get_db, None)
            else:
                app.dependency_overrides[get_db] = previous_override
        finally:
            try:
                if temp_engine is not None:
                    temp_engine.dispose()
            finally:
                engine = None
                TestingSessionLocal = None
                _TEMP_DB_PATH = None


@pytest.fixture()
def upload_dir(tmp_path, monkeypatch):
    directory = tmp_path / "uploads"
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(directory))
    monkeypatch.setattr(settings, "STORAGE_BACKEND", "local")
    storage_service.reset_storage_backend_cache()
    yield directory
    storage_service.reset_storage_backend_cache()


@pytest.fixture(scope="module")
def auth_headers():
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == "pdf_uploader@example.com").one()
        tok = jwt.encode(
            {"sub": str(user.id)}, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM
        )
    finally:
        db.close()
    return {"Authorization": f"Bearer {tok}"}


def _pdf_bytes(text="KYC due diligence declaration for PDF Uploader Company."):
    """A real, readable one-page PDF built by the parser library already used."""
    doc = fitz.open()
    try:
        page = doc.new_page()
        page.insert_text((72, 72), text)
        return doc.tobytes()
    finally:
        doc.close()


def _encrypted_pdf_bytes():
    doc = fitz.open()
    try:
        page = doc.new_page()
        page.insert_text((72, 72), "Secret document")
        return doc.tobytes(
            encryption=fitz.PDF_ENCRYPT_AES_256,
            owner_pw="owner-secret",
            user_pw="user-secret",
        )
    finally:
        doc.close()


def _upload(headers, data, filename, document_type="kyc_due_diligence"):
    with TestClient(app) as client:
        return client.post(
            "/documents/upload",
            headers=headers,
            data={"document_type": document_type},
            files={"file": (filename, data, "application/pdf")},
        )


def _stored_files(directory: Path):
    return [p for p in directory.rglob("*") if p.is_file()] if directory.exists() else []


def _doc_rows_for(user_id: uuid.UUID):
    db = TestingSessionLocal()
    try:
        return db.query(Document).filter(Document.user_id == user_id).all()
    finally:
        db.close()


def _user_id():
    db = TestingSessionLocal()
    try:
        return db.query(User).filter(User.email == "pdf_uploader@example.com").one().id
    finally:
        db.close()


def _doc_by_id(doc_id: str):
    db = TestingSessionLocal()
    try:
        return (
            db.query(Document)
            .filter(Document.id == uuid.UUID(doc_id))
            .first()
        )
    finally:
        db.close()


class TestValidPdf:
    def test_valid_pdf_is_extracted_and_stored(self, auth_headers, upload_dir):
        before = len(_doc_rows_for(_user_id()))
        res = _upload(auth_headers, _pdf_bytes(), "kyc.pdf", "kyc_due_diligence")
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["status"] == "success"
        assert body["document"]["verification_status"] == "extracted"
        assert len(_doc_rows_for(_user_id())) == before + 1
        assert len(_stored_files(upload_dir)) == 1

    def test_valid_pdf_as_general_document_waits_for_admin_review(
        self, auth_headers, upload_dir
    ):
        res = _upload(auth_headers, _pdf_bytes(), "supporting.pdf", "other")
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["status"] == "success"
        assert body["document"]["verification_status"] == "pending"
        assert len(_stored_files(upload_dir)) == 1


class TestInvalidPdf:
    @pytest.mark.parametrize(
        "payload",
        [
            b"%PDF-1.4\nthis is not a real pdf at all\n%%EOF\n",
            b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n",
        ],
    )
    def test_structurally_invalid_pdf_gets_clear_error_and_leaves_nothing(
        self, auth_headers, upload_dir, payload
    ):
        before = len(_doc_rows_for(_user_id()))
        res = _upload(auth_headers, payload, "broken.pdf", "kyc_due_diligence")

        assert res.status_code == 400, res.text
        detail = res.json()["detail"]
        assert isinstance(detail, str) and detail.strip()
        assert "PDF" in detail
        assert "upload" in detail.lower()
        # Never expose parser internals.
        for internal in ("fitz", "FileDataError", "Traceback", "MuPDF"):
            assert internal not in detail
        assert _stored_files(upload_dir) == []
        assert len(_doc_rows_for(_user_id())) == before

    def test_password_protected_pdf_gets_clear_error(self, auth_headers, upload_dir):
        before = len(_doc_rows_for(_user_id()))
        res = _upload(
            auth_headers, _encrypted_pdf_bytes(), "locked.pdf", "kyc_due_diligence"
        )

        assert res.status_code == 400, res.text
        detail = res.json()["detail"]
        assert "password" in detail.lower()
        assert "protected" in detail.lower()
        assert _stored_files(upload_dir) == []
        assert len(_doc_rows_for(_user_id())) == before

    def test_unsupported_file_type_is_still_refused(self, auth_headers, upload_dir):
        before = len(_doc_rows_for(_user_id()))
        res = _upload(auth_headers, b"MZ\x90\x00not allowed", "tool.exe", "other")

        assert res.status_code == 415, res.text
        assert "Unsupported file type" in res.json()["detail"]
        assert _stored_files(upload_dir) == []
        assert len(_doc_rows_for(_user_id())) == before


class TestProcessingFailure:
    def test_failed_processing_is_not_reported_as_success(
        self, auth_headers, upload_dir, monkeypatch
    ):
        from app.services import document_service as ds

        monkeypatch.setattr(
            ds,
            "process_document",
            lambda file_path, expected_type=None: {
                "status": "error",
                "error_code": "processing_failed",
                "error": "internal-parser-secret-token",
                "message": "internal-parser-secret-token",
            },
        )
        res = _upload(auth_headers, _pdf_bytes(), "unreadable.pdf", "kyc_due_diligence")

        assert res.status_code == 200, res.text
        body = res.json()
        assert body["status"] == "error"
        assert "internal-parser-secret-token" not in res.text
        assert body["message"]

        doc = _doc_by_id(body["document"]["id"])
        assert doc is not None
        assert doc.verification_status == DocumentStatus.rejected
        assert doc.ocr_extracted_data["processing_failed"] is True
        assert doc.ocr_extracted_data["rejection_reason"]
        assert "internal-parser-secret-token" not in str(doc.ocr_extracted_data)
        # The stored file is still referenced by the preserved row (not orphaned).
        assert len(_stored_files(upload_dir)) == 1
        assert storage_service.exists_stored(doc.file_url)

    def test_extractor_crash_keeps_document_pending_and_reports_failure(
        self, auth_headers, upload_dir, monkeypatch
    ):
        from app.services import document_service as ds

        def boom(file_path, expected_type=None):
            raise RuntimeError("tesseract-internal-secret")

        monkeypatch.setattr(ds, "process_document", boom)
        res = _upload(auth_headers, _pdf_bytes(), "crash.pdf", "kyc_due_diligence")

        assert res.status_code == 200, res.text
        body = res.json()
        assert body["status"] == "error"
        assert "tesseract-internal-secret" not in res.text

        doc = _doc_by_id(body["document"]["id"])
        assert doc is not None
        assert doc.verification_status == DocumentStatus.pending
        assert doc.verification_score is None
        assert doc.ocr_extracted_data["processing_failed"] is True
        assert "tesseract-internal-secret" not in str(doc.ocr_extracted_data)
        assert len(_stored_files(upload_dir)) == 1
        assert storage_service.exists_stored(doc.file_url)

    def test_readable_but_unrecognized_document_waits_for_manual_review(
        self, auth_headers, upload_dir
    ):
        res = _upload(
            auth_headers,
            _pdf_bytes("Quotation reference Q-100 for marine supplies. Total 500 USD."),
            "quote.pdf",
            "quotation",
        )

        assert res.status_code == 200, res.text
        body = res.json()
        assert body["document"]["verification_status"] == "pending"
        assert "manual review" in body["message"].lower()

        doc = _doc_by_id(body["document"]["id"])
        assert doc is not None
        assert doc.verification_status == DocumentStatus.pending
        assert doc.ocr_extracted_data["requires_manual_review"] is True
        assert doc.ocr_extracted_data["review_reason"]
        # Readable manual-review docs are not treated as processing failures.
        assert not doc.ocr_extracted_data.get("processing_failed")
        assert len(_stored_files(upload_dir)) == 1
