"""Company-side identity verification: submit and read YOUR OWN identities.

Every route resolves the company from the authenticated user's own profile through
``CompanyIdentityService``; no identity id is ever accepted from the client, so a
caller cannot submit for — or read — an identity their company does not hold.

Nothing here changes marketplace eligibility or ``CompanyIdentity.status``.
"""
import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.middleware.auth_guard import get_current_user
from app.models.company_identity import CompanyIdentity
from app.models.identity_verification import IdentityVerification
from app.models.user import User
from app.models.vendor_category import VendorType
from app.services.company_identity_service import CompanyIdentityService
from app.services.identity_verification_service import IdentityVerificationService

router = APIRouter(prefix="/company/identities", tags=["Company Identities"])


class SubmitVerificationRequest(BaseModel):
    """The caller's own documents to attach as evidence.

    At least one is required (422 ``documents_required`` otherwise): approval
    needs evidence, so an empty request is refused instead of queued.
    """

    document_ids: list[uuid.UUID] = Field(default_factory=list)


def _document_item(document) -> dict:
    return {
        "id": str(document.id),
        "document_type": document.document_type.value,
        "name": document.name,
        "verification_status": document.verification_status.value,
        "uploaded_at": document.created_at.isoformat() if document.created_at else None,
        # Owner-scoped download; the existing endpoint re-checks ownership.
        "file_url": f"/documents/{document.id}/file",
    }


def _verification_item(verification: Optional[IdentityVerification]) -> dict:
    if verification is None:
        return {
            "id": None,
            "status": "not_submitted",
            "submitted_at": None,
            "reviewed_at": None,
            "rejection_reason": None,
            "documents": [],
        }
    return {
        "id": str(verification.id),
        "status": verification.status.value,
        "submitted_at": (
            verification.submitted_at.isoformat() if verification.submitted_at else None
        ),
        "reviewed_at": (
            verification.reviewed_at.isoformat() if verification.reviewed_at else None
        ),
        # Shown to the account on purpose: it is why the request was rejected.
        "rejection_reason": verification.rejection_reason,
        # review_notes are internal and never serialized here.
        "documents": [_document_item(d) for d in verification.documents],
    }


def _identity_item(db: Session, identity: CompanyIdentity) -> dict:
    state, current = IdentityVerificationService.states_for(db, identity)
    return {
        "identity_type": identity.identity_type.value,
        # Lifecycle, deliberately separate from verification.
        "lifecycle_status": identity.status.value,
        "verification": _verification_item(current),
        "verification_state": state.value,
    }


def _own_identity(db: Session, user: User, identity_type: VendorType) -> CompanyIdentity:
    """The caller's identity of this type, or 403 (never someone else's)."""
    return CompanyIdentityService.require(db, user, identity_type)


@router.get("", summary="The company's identities and their verification state")
def list_my_identities(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    identities = CompanyIdentityService.identities_for_user(db, current_user)
    return {"identities": [_identity_item(db, i) for i in identities]}


@router.get(
    "/{identity_type}/verification",
    summary="One identity's current verification request and full history",
)
def get_my_verification(
    identity_type: VendorType,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    identity = _own_identity(db, current_user, identity_type)
    history = IdentityVerificationService.history(db, identity)
    return {
        "identity_type": identity_type.value,
        "lifecycle_status": identity.status.value,
        "verification_state": IdentityVerificationService.state(db, identity).value,
        "current": _verification_item(history[0] if history else None),
        # Append-only: every earlier decision keeps its reason and timestamps.
        "history": [
            {
                "id": str(row.id),
                "status": row.status.value,
                "submitted_at": (
                    row.submitted_at.isoformat() if row.submitted_at else None
                ),
                "reviewed_at": (
                    row.reviewed_at.isoformat() if row.reviewed_at else None
                ),
                "rejection_reason": row.rejection_reason,
            }
            for row in history
        ],
    }


@router.post(
    "/{identity_type}/verification",
    status_code=status.HTTP_201_CREATED,
    summary="Submit (or re-submit) verification for ONE identity",
)
def submit_my_verification(
    identity_type: VendorType,
    data: SubmitVerificationRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    verification = IdentityVerificationService.submit(
        db, current_user, identity_type, data.document_ids
    )
    return {
        "message": "Verification submitted.",
        "identity_type": identity_type.value,
        "verification": _verification_item(verification),
    }
