from app.models.profile import Profile, VerificationStatus
from app.models.document import DocumentStatus

import os
import uuid
from datetime import datetime

from fastapi import UploadFile, HTTPException, status, BackgroundTasks
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
import logging

from app.models.document import Document, DocumentType
from app.models.user import User
from app.schemas import document
from app.services.storage_service import (
    StorageError,
    delete_stored,
    generate_storage_key,
    get_storage_backend,
    validate_upload,
)
from app.services.admin_audit import (
    ACTION_APPROVED,
    ACTION_REJECTED,
    ENTITY_DOCUMENT,
    record_decision,
)
from app.services.ocr_service import (
    CONFIDENCE_REASON,
    DocumentUnreadableError,
    process_document,
    validate_document_structure,
)
from app.database import SessionLocal
from app.config import settings

logger = logging.getLogger(__name__)

# Safe, account-facing reasons stored with a failed document. They never carry
# parser exception text.
PROCESSING_FAILED_REASON = (
    "The file could not be read automatically. Please check the file and upload "
    "a readable copy."
)
PROCESSING_CRASH_REASON = (
    "The document was saved, but automatic processing could not run. It will be "
    "reviewed manually."
)
MANUAL_REVIEW_REASON = (
    "The file was read, but it could not be identified for automatic extraction. "
    "It has been saved for manual review."
)


def _get_category(doc_type: str) -> str:
    return {
        "vendor_registration": "vendor_reg",
        "kyc_due_diligence":   "kyc",
        "form_10f":            "foreign_tax",
        "no_pe_declaration":   "foreign_tax",
        "tax_invoice":         "invoice",
    }.get(doc_type, "other")


class DocumentService:

    @staticmethod
    async def upload_document(
        db: Session,
        user_id: uuid.UUID,
        document_type: DocumentType,
        file: UploadFile,
        background_tasks: BackgroundTasks = None
    ):

        # A sanitized basename: no directory components, so nothing the caller
        # types can influence where the object lands.
        original_name = os.path.basename((file.filename or "").replace("\\", "/"))

        limit = int(settings.MAX_UPLOAD_SIZE_MB) * 1024 * 1024

        # Read at most one byte over the cap. UploadFile.read(n) returns at
        # most n bytes, so memory is bounded by the cap (25 MB by default) and
        # an oversize body is refused without ever being buffered whole.
        content = await file.read(limit + 1)
        if content and len(content) > limit:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=(
                    "File too large. Maximum size is "
                    f"{settings.MAX_UPLOAD_SIZE_MB} MB."
                ),
            )

        # Extension allowlist AND byte signature, checked against the payload
        # itself: the filename and the browser's Content-Type are both
        # attacker-supplied. Raises 415 / 400 before anything is stored.
        extension = validate_upload(original_name, content)

        # A file with a valid header but an unreadable body (e.g. a corrupt
        # PDF) is refused here, before anything is stored: a clear error for
        # the account and no orphaned storage object or document row.
        try:
            validate_document_structure(extension, content)
        except DocumentUnreadableError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            )

        # A server-generated key: the uploaded filename never appears in it, so
        # two people uploading "invoice.pdf" cannot collide and a crafted name
        # cannot influence the object path.
        key = generate_storage_key("documents", user_id, extension)
        try:
            get_storage_backend().save(key, content)
        except StorageError:
            logger.exception("The storage backend could not save an upload")
            # Deliberately generic: bucket names, paths and provider messages
            # are operator detail, never client detail.
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="The document could not be stored. Please try again.",
            )

        doc_category = _get_category(document_type.value)

        document = Document(
            user_id=user_id,
            document_type=document_type,
            name=original_name,
            file_url=key,
            doc_category=doc_category,
            verification_status=DocumentStatus.pending
        )
        db.add(document)
        try:
            db.commit()
            db.refresh(document)
        except Exception:
            # A DB failure must not leave an unreferenced private document in
            # storage. Re-raise the original failure after removing the object.
            db.rollback()
            delete_stored(key)
            raise

        # Generic uploads ("other") are evidence for manual admin review and
        # deliberately skip OCR. Specialized document types keep the extraction
        # pipeline they were designed for.
        #
        # Extraction runs inline, in the threadpool so the event loop keeps
        # serving, because the upload response has to carry the extraction
        # payload the Upload and verification screens render (fields,
        # missing_fields, field_completion_rate, confidence_available). A
        # background pass could not report fields it had not produced yet -
        # clients received an empty payload and never saw their own result.
        if document_type != DocumentType.other:
            result = None
            processing_crashed = False
            try:
                # Parsers need a real file. The local backend hands over the
                # object itself; an object store downloads it to a temp copy
                # that is removed afterwards.
                with get_storage_backend().local_path(key) as local_file:
                    result = await run_in_threadpool(
                        process_document, local_file, document_type.value
                    )
            except Exception:
                # A crashing extractor must not fail the upload or the row:
                # the document stays pending and recoverable.
                logger.exception("OCR failed for document %s", document.id)
                processing_crashed = True

            if result is not None:
                try:
                    DocumentService._apply_extraction(document, result)
                    db.commit()
                except Exception:
                    logger.exception("Could not store extraction for %s", document.id)
                    db.rollback()
                db.refresh(document)
            elif processing_crashed:
                # Record that automatic processing did not run, so neither the
                # upload response nor the document list claims it did. The row
                # stays pending and the stored file stays referenced.
                try:
                    document.ocr_extracted_data = {
                        "fields": {},
                        "missing_fields": [],
                        "confidence_available": False,
                        "confidence_reason": CONFIDENCE_REASON,
                        "field_completion_rate": 0.0,
                        "processing_failed": True,
                        "review_reason": PROCESSING_CRASH_REASON,
                    }
                    db.commit()
                except Exception:
                    logger.exception("Could not store processing state for %s", document.id)
                    db.rollback()
                db.refresh(document)

        return document

    @staticmethod
    def _apply_extraction(document: Document, result: dict) -> None:
        """Write an extraction result onto the row (caller commits)."""
        if result.get("status") == "error":
            if result.get("error_code") == "unrecognized_type":
                # The file was read fine; it just needs a human to classify
                # it. Manual review, not rejection.
                document.ocr_extracted_data = {
                    "fields": {},
                    "missing_fields": [],
                    "confidence_available": False,
                    "confidence_reason": CONFIDENCE_REASON,
                    "field_completion_rate": 0.0,
                    "requires_manual_review": True,
                    "review_reason": MANUAL_REVIEW_REASON,
                }
                document.verification_status = DocumentStatus.pending
                return

            # The file could not be processed automatically. Keep a safe
            # rejection reason on the record; never store the parser's message.
            document.ocr_extracted_data = {
                "fields": {},
                "missing_fields": [],
                "confidence_available": False,
                "confidence_reason": CONFIDENCE_REASON,
                "field_completion_rate": 0.0,
                "processing_failed": True,
                "rejection_reason": PROCESSING_FAILED_REASON,
            }
            document.verification_status = DocumentStatus.rejected
            return

        detected_type = result.get("document_type")
        if detected_type and detected_type != "unknown":
            try:
                document.document_type = DocumentType(detected_type)
                document.doc_category = _get_category(document.document_type.value)
            except ValueError:
                pass

        document.extracted_text = result.get("extracted_text")
        document.ocr_extracted_data = {
            "fields": result.get("fields") or result.get("data") or {},
            "missing_fields": result.get("missing_fields", []),
            # H7: the engines report no per-field accuracy, so the stored score
            # is completeness only and `confidence_available` says exactly that.
            "confidence_available": bool(result.get("confidence_available", False)),
            "confidence_reason": result.get("confidence_reason"),
            "field_completion_rate": result.get("field_completion_rate"),
        }
        document.source = result.get("source")
        document.verification_score = float(result.get("confidence") or 0.0)
        document.verification_status = DocumentStatus.extracted

    @staticmethod
    def verify_document(
        db: Session,
        document_id: uuid.UUID,
        verifier_id: uuid.UUID | None = None,
        admin: User | None = None,
    ):
        """Approve ONE verification document.

        A document decision deliberately does NOT change the account's
        verification verdict. Account approval is a separate, audited action
        that also enforces the submission's rule (documents on file, and for a
        client a bank transfer awaiting verification). Approving a single
        document used to mark the whole profile verified, which let one click
        clear an account whose paperwork or payment had not been reviewed.
        """
        document = db.query(Document).filter(
            Document.id == document_id
        ).first()

        if not document:
            raise ValueError("Document not found")

        document.verification_status = DocumentStatus.verified
        if verifier_id is not None:
            document.verified_by = verifier_id
            document.verified_at = datetime.utcnow()

        record_decision(
            db,
            entity_type=ENTITY_DOCUMENT,
            entity_id=document.id,
            admin=admin,
            action=ACTION_APPROVED,
        )

        db.commit()
        db.refresh(document)

        return document

    @staticmethod
    def reject_document(
        db: Session,
        document_id: uuid.UUID,
        verifier_id: uuid.UUID | None = None,
        reason: str | None = None,
        admin: User | None = None,
    ):
        """Reject ONE document. A reason is mandatory and is shown to the account.

        As with approval, the account's own verdict is not touched here: the
        reviewer rejects the account explicitly (with its own reason) once the
        submission as a whole has been assessed.
        """
        clean_reason = (reason or "").strip()
        if len(clean_reason) < 3:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A rejection reason of at least 3 characters is required.",
            )

        document = db.query(Document).filter(
            Document.id == document_id
        ).first()

        if not document:
            raise ValueError("Document not found")

        document.verification_status = DocumentStatus.rejected
        if verifier_id is not None:
            document.verified_by = verifier_id
            document.verified_at = datetime.utcnow()

        record_decision(
            db,
            entity_type=ENTITY_DOCUMENT,
            entity_id=document.id,
            admin=admin,
            action=ACTION_REJECTED,
            reason=clean_reason,
        )

        db.commit()
        db.refresh(document)

        return document
